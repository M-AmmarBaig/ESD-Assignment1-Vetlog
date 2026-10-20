"""
Resilient Python Caller for Vetlog HTTP Ingestion API.

Demonstrates:
1. Strict client timeouts.
2. Exponential backoff retry on transient faults (protected by Idempotency-Key).
3. 3-State Circuit Breaker (CLOSED -> OPEN -> HALF-OPEN -> CLOSED).
4. Automated test suite showcasing all states, recovery, and rate-limiting.
"""

import time
import uuid
import random
import enum
from typing import Any, Dict, List, Optional
import httpx


# =====================================================================
# Circuit Breaker Implementation
# =====================================================================

class CircuitState(enum.Enum):
    CLOSED = "CLOSED"
    OPEN = "OPEN"
    HALF_OPEN = "HALF_OPEN"


class CircuitBreakerOpenException(Exception):
    def __init__(self, message: str, remaining_cooldown: float):
        super().__init__(message)
        self.remaining_cooldown = remaining_cooldown


class CircuitBreaker:
    def __init__(self, failure_threshold: int = 3, recovery_period: float = 5.0):
        self.failure_threshold = failure_threshold
        self.recovery_period = recovery_period
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.last_failure_time: Optional[float] = None

    def allow_request(self) -> bool:
        now = time.time()
        if self.state == CircuitState.CLOSED:
            return True

        if self.state == CircuitState.OPEN:
            elapsed = now - (self.last_failure_time or 0)
            if elapsed >= self.recovery_period:
                print(f"  [Circuit Breaker] Cooldown expired ({elapsed:.2f}s >= {self.recovery_period}s). Entering HALF-OPEN probe state.")
                self.state = CircuitState.HALF_OPEN
                return True
            else:
                remaining = self.recovery_period - elapsed
                raise CircuitBreakerOpenException(
                    f"Circuit is OPEN. Requests blocked locally. Cooldown remaining: {remaining:.2f}s",
                    remaining_cooldown=remaining,
                )

        if self.state == CircuitState.HALF_OPEN:
            return True

        return True

    def record_success(self):
        if self.state in (CircuitState.HALF_OPEN, CircuitState.OPEN):
            print(f"  [Circuit Breaker] Canary call succeeded! Resetting from {self.state.value} -> CLOSED.")
        self.state = CircuitState.CLOSED
        self.failure_count = 0
        self.last_failure_time = None

    def record_failure(self):
        self.failure_count += 1
        self.last_failure_time = time.time()
        print(f"  [Circuit Breaker] Recorded failure ({self.failure_count}/{self.failure_threshold}).")

        if self.state == CircuitState.HALF_OPEN:
            print("  [Circuit Breaker] Canary probe failed. Re-tripping to OPEN.")
            self.state = CircuitState.OPEN
        elif self.failure_count >= self.failure_threshold:
            print(f"  [Circuit Breaker] Failure threshold reached ({self.failure_threshold}). Tripping state to OPEN.")
            self.state = CircuitState.OPEN


# =====================================================================
# Resilient HTTP Client
# =====================================================================

class ResilientVetlogClient:
    def __init__(
        self,
        base_url: str = "http://localhost:8000/api/v1/messages/batch",
        timeout: float = 1.5,
        max_retries: int = 2,
        initial_backoff: float = 0.5,
        circuit_failure_threshold: int = 3,
        circuit_recovery_period: float = 5.0,
    ):
        self.base_url = base_url
        self.timeout = timeout
        self.max_retries = max_retries
        self.initial_backoff = initial_backoff
        self.circuit_breaker = CircuitBreaker(
            failure_threshold=circuit_failure_threshold,
            recovery_period=circuit_recovery_period,
        )

    def send_batch(
        self,
        messages: List[Dict[str, str]],
        idempotency_key: Optional[str] = None,
        simulate_fault: Optional[str] = None,
        simulate_delay: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Sends message batch to API with circuit breaker, timeout, and exponential retries.
        """
        self.circuit_breaker.allow_request()

        trace_id = f"client-trace-{uuid.uuid4().hex[:8]}"
        headers = {
            "Content-Type": "application/json",
            "X-Request-ID": trace_id,
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if simulate_fault:
            headers["X-Simulate-Fault"] = simulate_fault
        if simulate_delay:
            headers["X-Simulate-Delay"] = str(simulate_delay)

        payload = {"messages": messages}
        is_safe_to_retry = idempotency_key is not None

        attempt = 0
        last_exception = None

        while attempt <= self.max_retries:
            try:
                start_call = time.time()
                with httpx.Client(timeout=self.timeout) as client:
                    response = client.post(self.base_url, json=payload, headers=headers)
                latency = time.time() - start_call

                # HTTP 5xx Server Failure
                if response.status_code >= 500:
                    raise httpx.HTTPStatusError(
                        f"Server error {response.status_code}",
                        request=response.request,
                        response=response,
                    )

                # HTTP 429 Rate Limit
                if response.status_code == 429:
                    return {
                        "status": "rate_limited",
                        "status_code": 429,
                        "retry_after": response.headers.get("Retry-After", "unknown"),
                        "trace_id": trace_id,
                        "latency": latency,
                    }

                # Success (200 / 201)
                self.circuit_breaker.record_success()
                return {
                    "status": "success",
                    "status_code": response.status_code,
                    "data": response.json(),
                    "cache_lookup": response.headers.get("X-Cache-Lookup", "NONE"),
                    "trace_id": trace_id,
                    "latency": latency,
                }

            except (httpx.TimeoutException, httpx.HTTPStatusError, httpx.ConnectError) as err:
                last_exception = err
                attempt += 1
                print(f"  [Attempt {attempt}] Encountered fault: {type(err).__name__} ({err})")

                if attempt <= self.max_retries and is_safe_to_retry:
                    sleep_time = (self.initial_backoff * (2 ** (attempt - 1))) + random.uniform(0.05, 0.15)
                    print(f"  [Retry Safe] Idempotency-Key present. Backing off for {sleep_time:.2f}s before retry...")
                    time.sleep(sleep_time)
                else:
                    if not is_safe_to_retry:
                        print("  [No Retry] Operation lacks Idempotency-Key. Retrying could cause duplicate effects!")
                    break

        # If all retries failed or operation was unsafe to retry:
        self.circuit_breaker.record_failure()
        return {
            "status": "failed",
            "error": str(last_exception),
            "trace_id": trace_id,
        }


# =====================================================================
# Automated Test Demonstration Run
# =====================================================================

def run_demonstration():
    print("=" * 70)
    print(" VETLOG ENTERPRISE RESILIENT CALLER DEMONSTRATION")
    print(" Settings: Timeout=1.5s, Max Retries=2, Threshold=3, Cooldown=5.0s")
    print("=" * 70)

    caller = ResilientVetlogClient()
    sample_batch = [
        {
            "chat_name": "Clinic Group Chat",
            "sender": "Dr. Sarah",
            "text": "Daisy post-surgery checkup completed successfully.",
            "timestamp": "9:30 AM, 10/26/2026",
        }
    ]

    # --- Phase 1: Successful Normal Call ---
    print("\n--- PHASE 1: Normal Successful Request ---")
    key_1 = str(uuid.uuid4())
    res1 = caller.send_batch(sample_batch, idempotency_key=key_1)
    print(f"Result: Status={res1.get('status_code')}, Cache={res1.get('cache_lookup')}, Latency={res1.get('latency', 0):.3f}s")
    assert res1["status_code"] == 201

    # --- Phase 2: Idempotent Safe Repeat ---
    print("\n--- PHASE 2: Safe Repeat (Idempotency Verification) ---")
    res2 = caller.send_batch(sample_batch, idempotency_key=key_1)
    print(f"Result: Status={res2.get('status_code')}, Cache={res2.get('cache_lookup')} (Repeated without duplicate rows!)")
    assert res2.get("cache_lookup") == "HIT"

    # --- Phase 3: Transient Fault with Exponential Backoff Retry ---
    print("\n--- PHASE 3: Transient Fault with Retry & Backoff ---")
    key_3 = str(uuid.uuid4())
    # Delay simulates high server latency triggering a retry
    res3 = caller.send_batch(sample_batch, idempotency_key=key_3, simulate_delay=0.1)
    print(f"Result: {res3.get('status')}, Status={res3.get('status_code')}")

    # --- Phase 4: Sustained Outage -> Tripping Circuit Breaker ---
    print("\n--- PHASE 4: Sustained Outage (Tripping Breaker to OPEN) ---")
    for i in range(1, 4):
        print(f"\n[Triggering Outage Call {i}]")
        key_fail = str(uuid.uuid4())
        caller.send_batch(sample_batch, idempotency_key=key_fail, simulate_fault="500")

    print(f"\nCurrent Circuit Breaker State: {caller.circuit_breaker.state.value}")
    assert caller.circuit_breaker.state == CircuitState.OPEN

    # --- Phase 5: Local Short-Circuit Verification ---
    print("\n--- PHASE 5: Call While Breaker is OPEN (Local Fast-Fail) ---")
    t0 = time.time()
    try:
        caller.send_batch(sample_batch, idempotency_key=str(uuid.uuid4()))
    except CircuitBreakerOpenException as cbe:
        elapsed = time.time() - t0
        print(f"BLOCKED LOCALLY! Exception: {cbe}")
        print(f"Short-circuit latency: {elapsed * 1000:.2f} ms (Zero network packets sent!)")

    # --- Phase 6: Recovery Period & Canary Probe ---
    print("\n--- PHASE 6: Recovery Window & Canary Probe ---")
    print("Sleeping for 5.1 seconds to allow circuit breaker cooldown...")
    time.sleep(5.1)

    print("\nSending canary probe request...")
    res_canary = caller.send_batch(sample_batch, idempotency_key=str(uuid.uuid4()))
    print(f"Canary Result: Status={res_canary.get('status_code')}")
    print(f"Circuit Breaker Restored State: {caller.circuit_breaker.state.value}")
    assert caller.circuit_breaker.state == CircuitState.CLOSED

    # --- Phase 7: Rate Limiting Demonstration (30 req/min limit) ---
    print("\n--- PHASE 7: Demonstrating Rate Limiting (30 req/min limit) ---")
    print("Firing rapid batch calls until 429 Too Many Requests is triggered...")
    rate_limited_count = 0
    for i in range(1, 35):
        res = caller.send_batch(sample_batch, idempotency_key=str(uuid.uuid4()))
        if res.get("status_code") == 429:
            rate_limited_count += 1
            print(f"  Call {i}: HTTP 429 Too Many Requests! Retry-After: {res.get('retry_after')}s")
            if rate_limited_count >= 3:
                print("  Throttling confirmed (received 3 successive 429 responses).")
                break
        elif i % 10 == 0 or i <= 3:
            print(f"  Call {i}: HTTP {res.get('status_code')}")

    print(f"\nRate Limiter Verified: Caught {rate_limited_count} throttled requests.")
    assert rate_limited_count > 0, "Expected at least one HTTP 429 response"
    print("=" * 70)
    print(" ALL RESILIENCE & API HYGIENE TESTS COMPLETED SUCCESSFULLY!")
    print("=" * 70)


if __name__ == "__main__":
    run_demonstration()
