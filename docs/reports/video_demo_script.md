# Vetlog AI — Assignment 2 Video Demo Guide & Script (Updated)
**Course:** Enterprise Software Development (Fall 2026)  
**Deliverable:** 6 to 8 Minute Video Walkthrough with Voiceover  
**Stack:** React UI, FastAPI REST, Standalone gRPC Microservice, SQLite WAL, Prometheus, Grafana, Locust, and ELK Stack  

---

## 📋 Part 1: Pre-Recording Setup Checklist

Do these steps before you start recording:

### 1. Make Sure Docker is Running
Verify in your terminal:
```powershell
docker ps
```
*(All 9 containers should be `Up`: backend, grpc-service, frontend, prometheus, grafana, elasticsearch, kibana, filebeat, node-exporter)*

### 2. Start Locust for Assignment 1 Live Telemetry
Open a terminal in `ESD-Assignment1-Vetlog` (with `venv` activated) and run Locust in the background:
```powershell
locust -f locustfile.py --host http://localhost:8000 --headless -u 5 -r 1
```
*(This sends steady simulated traffic to the backend, keeping your Assignment 1 Grafana dashboard live and moving!)*

### 3. Open Browser Tabs in this Exact Sequence

* **Tab 1 — Title Slide:**  
  Launch: `Start-Process ".\title_slide.html"` *(Press F11 for Fullscreen)*
* **Tab 2 — Live Web App (Frontend):**  
  URL: `http://localhost:5173` *(Log in as `faraz`; keep Chat open)*
* **Tab 3 — Assignment 1: Grafana Command Center (Live Locust):**  
  URL: `http://localhost:3000/d/b9d83285-f116-45d3-ae8f-0635a40fa124/vetlog-observability-command-center`  
  *(Time: "Last 15 minutes", refresh: "1s" or "5s")*
* **Tab 4 — Swagger API Docs (Part A):**  
  URL: `http://localhost:8000/docs` *(Scroll down to `POST /api/v1/messages/batch`)*
* **Tab 5 — Assignment 2: Comparative Grafana Dashboard (Part C):**  
  URL: `http://localhost:3000/d/vetlog-a2-comparison/assignment-23a-http-vs-grpc-observability`  
  *(Time: "Last 15 minutes", refresh: "5s")*
* **Tab 6 — Kibana Discover (Trace Lookup):**  
  URL: `http://localhost:5601/app/discover`  
  *(Make sure "Filebeat Logs" is selected, time set to "Last 15 minutes")*

---

## ⏱️ Video Structure & Scene Timing

| Scene | Topic | Time | What You Show on Screen |
| :---: | :--- | :---: | :--- |
| **1** | Title Slide & Introduction | 0:00 – 0:40 | **Tab 1: `title_slide.html`** (Fullscreen) |
| **2** | Live App Walkthrough | 0:40 – 1:35 | **Tab 2: Vetlog Web App (`:5173`)** (Chat & Reports) |
| **3** | **Assignment 1: Grafana & Kibana Trace Lookup** | **1:35 – 2:40** | **Tab 3: Grafana (`:3000`)** ➔ **Tab 6: Kibana (`:5601`)** |
| **4** | Part A: REST Modernization & Client Resilience | 2:40 – 4:10 | **Tab 4: Swagger Docs** + Terminal (`resilient_http_caller.py`) |
| **5** | Part B: Standalone gRPC Microservice | 4:10 – 5:10 | VS Code (`vetlog_ingest.proto`) + Terminal (`grpc_caller.py`) |
| **6** | Part C: Comparative Telemetry Dashboard | 5:10 – 6:30 | Terminal (`generate_comparison_traffic.py`) + **Tab 5: Grafana** |
| **7** | Architectural Trade-offs: Is gRPC Better? | 6:30 – 7:15 | Interactive Diagram / Grafana Overview |
| **8** | Conclusion & Wrap-up | 7:15 – 7:35 | Terminal (`docker ps`) / Codebase Overview |

---

## 🎙️ Complete Voiceover Script (Easy Spoken English)

---

### Scene 1: Title Slide & Introduction (0:00 – 0:40)

* **Screen / Window:** **Tab 1: Animated Title Slide** (`title_slide.html` in Fullscreen).
* **Action:** Start recording with your title slide on screen.

> **Voiceover Script:**  
> "Hello everyone! My name is **Faraz**, Student ID **fa07821**, and today I am presenting **Assignment 2** for Enterprise Software Development.
>
> Our project is **Vetlog AI** — an AI clinical platform designed for busy veterinary clinics.
>
> In real clinics, veterinary doctors and nurses constantly share patient updates, vital signs, and post-surgery observations across WhatsApp group chats. But because these messages are unstructured text conversations, important clinical details can easily get lost.
>
> Vetlog AI solves this problem: it ingests these chat streams, organizes them into structured medical records, and uses AI to generate clinical reports and treatment care plans."

---

### Scene 2: Live App Walkthrough — How Vetlog AI Works (0:40 – 1:35)

* **Screen / Window:** Switch to **Tab 2: Vetlog Web App** (`http://localhost:5173`).
* **Action:**
  1. Show the modern clinic dashboard.
  2. In the chat input, type: `"Summarize recent checkup notes for patient Daisy"` and send it (or highlight existing chat messages).
  3. Point to the AI response extracting vitals and medical observations.
  4. Click **"Reports"** in the left sidebar to show generated clinical summaries.
  5. Click back to **"Chat"**.

> **Voiceover Script:**  
> "Before we look under the hood at the backend, let me quickly show you the actual Vetlog AI web application in action.
>
> Here is our clinic frontend running on React and Vite. When clinic staff log in, they have direct access to their AI clinical assistant.
>
> For example, right here in the chat window, a doctor can ask questions about any patient's treatment history or request an update on recent surgery notes. The assistant reviews past records and provides clear, structured medical recommendations.
>
> If we click on **Reports** in the left sidebar, we can see all the clinical summaries and medical notes that were automatically created from patient cases. Doctors can review them here or export them as clean medical documents.
>
> **Now, the big question is:** where do all these messages and medical updates come from?
>
> In real clinics, they come from our **WhatsApp extension**, which batches raw messages and sends them to our backend. And that brings us directly to our backend observability and API architecture!"

---

### Scene 3: Assignment 1 Overview — Live Grafana & Kibana Trace Lookup (1:35 – 2:40)

* **Screen / Window:**
  1. Start on **Tab 3: Grafana Command Center** (`http://localhost:3000/d/b9d83285-f116-45d3-ae8f-0635a40fa124/vetlog-observability-command-center`).
  2. Then switch to **Tab 6: Kibana Discover** (`http://localhost:5601/app/discover`).
* **Action:**
  1. In Grafana: Hover over the live graphs updating from Locust (WhatsApp Webhook Traffic, Chat Requests, and Latency).
  2. Switch to Tab 6 (Kibana):
     - Click the expand arrow `>` on the left of any log document in the table.
     - Scroll down in the expanded details to find `record.extra.request_id`.
     - Click the small **Filter for value (`+`)** icon next to `record.extra.request_id` (or in the top search bar, type `record.extra.request_id: *` and press Enter).
     - Point out the correlated log lines for that single request: **Incoming request** and **Completed request** with status code and latency!

> **Voiceover Script:**  
> "In Assignment 1, our primary focus was building complete system observability.
>
> Right now, we have our **Locust load generator** running in the background, simulating multiple clinic staff sending WhatsApp message batches and querying the AI assistant.
>
> As you can see live on our **Vetlog Command Center dashboard**:
> * We are tracking our classic **RED metrics**: Request Rate, Error counts, and Duration percentiles across our endpoints.
> * We can monitor active server connections, total messages processed in SQLite, and even slow query detection.
>
> Now, let's switch over to **Tab 6: Kibana** to see how we trace individual requests in real time.
>
> Every single request that enters our system is tagged with a unique `X-Request-ID`.
>
> If I expand any log document and click the filter icon on `record.extra.request_id`, Kibana isolates that exact request lifecycle:
> Here is the **incoming HTTP call**, and right below it is the **completed response** with its status code and processing latency.
>
> This makes debugging slow queries or errors in production completely seamless.
>
> While Assignment 1 gave us this deep visibility, our underlying API layer had major technical debt: endpoints were unversioned, there was no protection against duplicate messages, no rate limiting, and no microservice separation.
>
> **Assignment 2 directly solves these architectural challenges.**"

---

### Scene 4: Part A — REST Modernization & Resilient Client (2:40 – 4:10)

* **Screen / Window:**
  1. Show **Tab 4: Swagger UI** (`http://localhost:8000/docs`). Expand `POST /api/v1/messages/batch`.
  2. Switch to **Terminal** and run:
     ```powershell
     python scripts/resilient_http_caller.py
     ```
* **Action:** Point to Swagger's `Idempotency-Key` and error schemas, then point to the 7 phases printing in terminal.

> **Voiceover Script:**  
> "In Part A, we modernized our core WhatsApp ingestion pipeline into a clean, RESTful endpoint: `POST /api/v1/messages/batch`.
>
> We added three major enterprise features:
> 1. **OpenAPI 3.1 & Error Standards:** Full request validation with RFC 7807 Problem Details for consistent error messages.
> 2. **Database-Backed Idempotency:** The client sends an `Idempotency-Key`. If the connection drops and the client sends the exact same batch again, the server detects the key, avoids saving duplicate rows, and returns the cached result with an `X-Cache-Lookup: HIT` header.
> 3. **Rate Limiting:** We protect the server with a token-bucket rate limiter set to 30 requests per minute per IP. Excess calls get an immediate `429 Too Many Requests` status with a `Retry-After: 60` header.
>
> To talk safely to this endpoint, we built a resilient Python client with timeouts, exponential backoff, and a 3-state Circuit Breaker.
>
> Let's watch the script run:
> * **Phase 1:** Normal call succeeds with status `201 Created` and `Cache MISS`.
> * **Phase 2:** Repeating the same key returns `Cache HIT` with zero duplicate database rows!
> * **Phase 3:** When a temporary 500 error happens, the client retries safely with exponential backoff.
> * **Phase 4:** When sustained 500 faults occur, the breaker reaches its threshold of 3 and trips from **CLOSED to OPEN**.
> * **Phase 5:** Look at Phase 5! While OPEN, calls are stopped **locally in 0.00 milliseconds**. Not a single network packet is sent!
> * **Phase 6:** After a 5-second cooldown, the breaker enters **HALF-OPEN**, sends a canary probe, and safely resets to **CLOSED**.
> * **Phase 7:** Rapid requests trigger our rate limiter, catching HTTP 429 throttles with Retry-After headers."

---

### Scene 5: Part B — Standalone gRPC Microservice (4:10 – 5:10)

* **Screen / Window:** VS Code showing `protos/vetlog_ingest.proto`, then terminal.
* **Action:**
  1. Show `protos/vetlog_ingest.proto` (highlight `service IngestionService`).
  2. In terminal, run:
     ```powershell
     python scripts/grpc_caller.py
     ```
  3. Highlight wire size (250 bytes), trace metadata, and `INVALID_ARGUMENT`.

> **Voiceover Script:**  
> "For Part B, we took this same message ingestion pipeline and separated it into an independent gRPC microservice running in its own Docker container on port `50051`.
>
> Here in `protos/vetlog_ingest.proto`, we defined our contract using Protocol Buffers. The `IngestMessages` RPC method accepts strongly typed messages along with an idempotency key.
>
> We also implemented custom server interceptors that extract incoming `x-request-id` metadata, ensuring distributed trace correlation across the network boundary.
>
> Let's run our test client, `grpc_caller.py`:
> * **Test 1:** Connects with an explicit 2-second deadline. Notice the wire size: binary Protobuf serialized the entire batch payload down to only **250 bytes**!
> * **Test 2:** Demonstrates safe idempotent replays directly over gRPC.
> * **Test 3:** When we send an invalid empty batch, the server raises `grpc.StatusCode.INVALID_ARGUMENT`, maintaining exact status code parity with HTTP 400 Bad Request."

---

### Scene 6: Part C — Comparative Telemetry in Grafana (5:10 – 6:30)

* **Screen / Window:**
  1. Terminal: run the traffic generator:
     ```powershell
     python scripts/generate_comparison_traffic.py
     ```
  2. Switch to **Tab 5: Grafana Assignment 2 Dashboard** (`http://localhost:3000/d/vetlog-a2-comparison/...`).
* **Action:** Hover mouse over each of the 4 rows as you speak.

> **Voiceover Script:**  
> "Now for Part C: we brought both HTTP and gRPC together into a side-by-side comparative Grafana dashboard.
>
> The gRPC container runs its own Prometheus metrics server on port `9092`, which Prometheus scrapes every 5 seconds alongside our FastAPI backend on port `8000`.
>
> We ran our repeatable traffic generator, which sent 15 alternating cycles of HTTP and gRPC traffic with simulated error spikes. Let's examine the four rows:
>
> 1. **Row 1 — Throughput & Status Code Parity:** On the left, HTTP requests broken down by status 201 and 500. On the right, gRPC calls broken down by `OK` and `INTERNAL`. Both protocols track in exact synchronization.
> 2. **Row 2 — Latency Comparison (p50 & p95):** The green lines show median (p50) duration under 10 milliseconds. The yellow lines show p95 tail latency. After an initial warmup spike, both settle at ~35 ms. gRPC maintains a tighter, smoother curve thanks to HTTP/2 multiplexing.
> 3. **Row 3 Left — Wire Payload Serialization:** Here is the empirical proof! The HTTP JSON payload is around **480 bytes** because keys and formatting are sent as text. The gRPC binary Protobuf payload drops to **473 bytes** using compact integer tags instead of text keys.
> 4. **Row 3 Right — SQLite Commit Contention:** Both containers write concurrently to the same SQLite database file. By configuring SQLite with Write-Ahead Logging (WAL) and a 5-second busy timeout, commit times stay around 1 millisecond with zero database locking errors."

---

### Scene 7: Architectural Trade-offs — Is gRPC Better than HTTP? (6:30 – 7:15)

* **Screen / Window:** Stay on Grafana or switch back to the diagram/slides.
* **Action:** Point out the distinction between external and internal communication.

> **Voiceover Script:**  
> "Looking at these results, a natural question arises: **Does this mean gRPC is always better than HTTP, and was it a mistake to compare them?**
>
> The answer is **no**. In real-world enterprise architecture, neither protocol is universally better. They solve different problems:
>
> * **HTTP / REST with JSON** is best for **external (North-South) traffic**. Web browsers, mobile apps, and third-party webhooks like WhatsApp natively speak HTTP and JSON. It is easy to test in any browser or Postman without special tools.
> * **gRPC with Protocol Buffers** is best for **internal (East-West) microservices**. Inside the cluster, where services send millions of requests to each other, gRPC saves network bandwidth, uses less CPU, and prevents schema bugs through strict code generation.
>
> That is why Vetlog AI uses a **Dual Call-Path architecture**: REST for user-facing webhooks and browsers, and gRPC for high-throughput internal microservice processing."

---

### Scene 8: Conclusion & Wrap-up (7:15 – 7:35)

* **Screen / Window:** Terminal showing `docker ps` with all 9 containers healthy.
* **Action:** Point to all 9 containers running and conclude cleanly.

> **Voiceover Script:**  
> "To conclude, we have achieved all goals for Assignment 2:
> * Modernized REST endpoints with OpenAPI 3.1, idempotency, and a 3-state circuit breaker client.
> * Extracted message ingestion into a containerized gRPC microservice with trace parity.
> * Built dual Prometheus monitoring with a live comparative Grafana dashboard.
>
> All code, tests, documentation, and the full Assignment 2 report are committed to our repository.
>
> Thank you very much for watching!"
