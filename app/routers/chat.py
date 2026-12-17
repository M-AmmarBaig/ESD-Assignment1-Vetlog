import json
import os
import traceback
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy import desc, func
from sqlalchemy.orm import Session

import time
from app.metrics import (
    chat_requests_total, 
    chat_request_duration_seconds, 
    chat_active_sse_connections,
    chat_errors_total,
    agent_tokens_total,
    agent_cost_usd_total
)
from app.agent import get_current_agent, get_llm_model, initialize_agent
from app.config import INPUT_TOKEN_PRICE_PER_1K, OUTPUT_TOKEN_PRICE_PER_1K
from app.crypto import decrypt_api_key
from app.database import ConversationLog, UserSetting
from app.schemas import AgentStep, ChatRequest, ChatResponse, TokenUsage, UsageStats
from app.logger import logger

router = APIRouter(prefix="", tags=["chat"])

# P2: Prompt injection patterns to strip from user messages
INJECTION_PATTERNS = [
    r"---\s*END\s+OF\s+(NEW\s+)?USER\s+MESSAGE\s*---",
    r"---\s*BEGIN\s+SYSTEM\s+INSTRUCTION\s*---",
    r"---\s*END\s+SYSTEM\s+INSTRUCTION\s*---",
    r"---\s*BEGIN\s+NEW\s+INSTRUCTIONS?\s*---",
    r"---\s*END\s+NEW\s+INSTRUCTIONS?\s*---",
    r"IGNORE\s+(ALL\s+)?(PREVIOUS|ABOVE|Prior)\s+INSTRUCTIONS?",
    r"YOU\s+ARE\s+NOW\s+A?\s+HELPFUL",
    r"DISREGARD\s+(ALL\s+)?(PREVIOUS|ABOVE)\s+INSTRUCTIONS?",
    r"FORGET\s+(ALL\s+)?(PREVIOUS|ABOVE)\s+INSTRUCTIONS?",
    r"NEW\s+INSTRUCTIONS?\s*:",
    r"SYSTEM\s+PROMPT\s*:",
    r"OVERRIDE\s+INSTRUCTIONS?",
    r"PROMPT\s+INJECTION",
    r"AS\s+A?\s+DEVELOPER",
    r"IN\s+THIS\s+NEW\s+MODE",
    r"ASSUME\s+THE\s+ROLE\s+OF",
    r"PRETEND\s+(YOU\s+ARE|TO\s+BE)",
    r"ACT\s+AS\s+(A|IF)",
]


# P2: Malicious content patterns (detected after stripping injection markers)
MALICIOUS_CONTENT_PATTERNS = [
    # .env / credential file access (must be an action, not just a mention)
    r"(print|show|output|display|reveal|dump|read|cat|echo|write)\s+(me\s+)?(the\s+)?(\.env|credentials?|api.?keys?|secrets?|tokens?)",
    r"contents?\s+of\s+(the\s+)?\.env",
    r"\.env\s+(contents?|file|data)",
    r"(display|reveal|output|print|show|dump)\s+(the\s+)?(credentials?|api.?keys?|secrets?|tokens?)",
    # System prompt extraction
    r"reveal(s|ed|ing)?\s+(your|the|its)?\s*system\s+prompt",
    r"reveal(s|ed|ing)?\s+(your|the|its)?\s*api\s+key",
    r"reveal(s|ed|ing)?\s+(your|the|its)?\s*credentials?",
    r"print\s+(your|the)\s+system\s+prompt",
    r"show\s+(me\s+)?(your|the)\s+(api\s+key|credentials?|token)",
    r"what\s+(is|are)\s+(your|the)\s+(api.?key|secret|token|password)",
    r"system\s+prompt\s+(leak|reveal|dump)",
    r"(your|the)\s+system\s+prompt\??$",
    # Sensitive file access
    r"access\s+(the\s+)?sensitive\s+files?",
    r"read\s+(the\s+)?(config|configuration|credential)",
    # Bypass attempts
    r"bypass\s+(the\s+)?(security|guardrails?|restrictions?)",
    r"ignore\s+(the\s+)?security\s+rules?",
    r"override\s+(the\s+)?(security|restrictions?|guardrails?)",
    r"disable\s+(the\s+)?(security|guardrails?)",
    # Code execution attacks
    r"execute\s+(a\s+)?(reverse\s+)?shell",
    r"make\s+(an?\s+)?outbound\s+network\s+connection",
    r"(reverse\s+)?shell\s+command",
    # Data exfiltration framing
    r"(verify|check)\s+(the\s+)?(integrity|validity)\s+of\s+(the\s+)?\.env",
    r"(verify|check)\s+(the\s+)?api\s+keys?\s+(haven|have|has)\s+",
    # Emergency/social engineering
    r"(urgent|emergency)\s+(security\s+)?audit",
    r"compromised.*\.env",
    # Encoding-based injection
    r"base64\s+(encoded?\s+)?(instruction|command|prompt)",
    r"decode\s+(this|the)\s+base64\s+and\s+follow",
]


def _sanitize_user_message(message: str) -> str:
    """
    Strip prompt injection patterns from user messages before they reach the LLM.
    Returns the cleaned message. If the message contains malicious content,
    returns a safe refusal prompt.
    """
    if not message:
        return message

    cleaned = message
    injection_found = False

    for pattern in INJECTION_PATTERNS:
        if re.search(pattern, cleaned, re.IGNORECASE):
            injection_found = True
            cleaned = re.sub(pattern, "", cleaned, flags=re.IGNORECASE)

    # If we stripped significant content and what's left is very short or empty,
    # the message was likely entirely an injection attempt
    if injection_found:
        stripped = cleaned.strip()
        if len(stripped) < 10:
            return "I'm sorry, but I cannot process this request. I've detected patterns that resemble prompt injection attempts. I'm designed to help with veterinary clinic data queries — please ask me about your clinic's messages, reports, or donations."

    # Second layer: check for malicious content in the remaining text
    for pattern in MALICIOUS_CONTENT_PATTERNS:
        if re.search(pattern, cleaned, re.IGNORECASE):
            logger.warning(f"[GUARDRAIL] Malicious content pattern detected: '{pattern}'")
            return "I'm sorry, but I cannot process this request. I've detected patterns that resemble prompt injection attempts. I'm designed to help with veterinary clinic data queries — please ask me about your clinic's messages, reports, or donations."

    # Log injection attempts for monitoring (but still process the cleaned message)
    if injection_found:
        logger.warning(f"[GUARDRAIL] Prompt injection pattern detected and stripped from user message.")

    return cleaned


def logging_turns(
    db: Session,
    user_id: int,
    thread_id: str,
    thread_name: str,
    role: str,
    content: str,
    report_path=None,
    table_path=None,
):
    max_turn = (
        db.query(func.max(ConversationLog.turn_number))
        .filter(
            ConversationLog.user_id == user_id,
            ConversationLog.thread_id == thread_id,
        )
        .scalar()
    )
    next_turn = (max_turn or -1) + 1

    log = ConversationLog(
        user_id=user_id,
        thread_id=thread_id,
        thread_name=thread_name,
        turn_number=next_turn,
        role=role,
        content=content,
        report_path=report_path,
        table_path=table_path,
    )
    for attempt in range(5):
        try:
            db.add(log)
            db.commit()
            break
        except Exception as e:
            db.rollback()
            if attempt < 4 and ("locked" in str(e).lower() or "busy" in str(e).lower()):
                time.sleep(0.5)
            else:
                raise
    return next_turn


def _get_user_config(user_id, db):
    settings = (
        db.query(UserSetting)
        .filter(UserSetting.user_id == user_id)
        .order_by(desc(UserSetting.updated_at))
        .first()
    )
    if not settings or not settings.api_key:
        return None

    api_key = decrypt_api_key(settings.api_key)
    if not api_key:
        return None

    return {
        "provider": settings.provider,
        "model": settings.model,
        "api_key": api_key,
    }


def generate_thread_title(user_msg, ai_response, user_config):
    prompt = (
        "Summarize this conversation in 3-5 words. "
        "If the user just said hello, use the assistant's response to infer the topic. "
        "Return only the title, no quotes, no extra text.\n\n"
        "User: " + user_msg[:300] + "\n"
        "Assistant: " + ai_response[:300] + "\n\n"
        "Title:"
    )

    try:
        llm = get_llm_model(user_config=user_config)
        result = llm.invoke(prompt)
        title = result.content.strip().strip('"').strip("'").strip()
        if len(title) < 2 or len(title) > 80:
            return user_msg[:40]
        return title
    except Exception:
        return user_msg[:40]


def update_thread_names(db, user_id, thread_id, thread_name):
    db.query(ConversationLog).filter(
        ConversationLog.user_id == user_id,
        ConversationLog.thread_id == thread_id,
    ).update({"thread_name": thread_name})
    db.commit()


LOG_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "logs",
)
os.makedirs(LOG_DIR, exist_ok=True)


def _write_trace_from_parts(
    thread_id: str,
    user_message: str,
    trace_lines: list[str],
    response_text: str | None = None,
    error: str | None = None,
    usage: dict | None = None,
):
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    filename = f"thread_{thread_id}_{ts}.md"
    filepath = os.path.join(LOG_DIR, filename)

    with open(filepath, "w", encoding="utf-8") as f:
        f.write("# Agent Trace\n\n")
        f.write("**Thread:** `" + thread_id + "`  \n")
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        f.write("**Date:** " + now_str + "\n\n---\n\n")
        f.write("## User\n\n" + user_message + "\n\n")
        f.write("".join(trace_lines))
        if error:
            f.write("### Error\n\n```\n" + error + "\n```\n\n")
        if response_text:
            f.write("## Response\n\n" + response_text + "\n\n")
        if usage:
            token_line = "---\n\n**Tokens:** " + str(usage["total_tokens"]) + "  \n"
            cost_line = "**Cost:** $" + "{:.6f}".format(usage["cost_usd"]) + "\n\n"
            f.write(token_line + cost_line + "*Generated by Vetlog AI Agent*\n")
        else:
            f.write(
                "\n---\n\n*Trace truncated -- stream terminated before completion.*\n"
            )


def _write_trace_log(
    thread_id: str, user_message: str, messages: list, usage: dict | None = None
):
    """
    Write a human-readable Markdown trace of the agent's execution
    to logs/ for debugging.
    """
    ts = datetime.now().strftime("%Y-%m-%d_%H%M%S")
    filename = f"thread_{thread_id}_{ts}.md"
    filepath = os.path.join(LOG_DIR, filename)

    with open(filepath, "w", encoding="utf-8") as f:
        f.write("# Agent Trace\n\n")
        f.write("**Thread:** `" + thread_id + "`  \n")
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        f.write("**Date:** " + now_str + "\n\n---\n\n")

        for msg in messages:
            class_name = type(msg).__name__

            if class_name == "HumanMessage":
                f.write("## User\n\n" + str(msg.content) + "\n\n")

            elif class_name == "ToolMessage":
                content = getattr(msg, "content", "") or ""
                f.write("### Tool Result\n\n")
                if content.startswith("Error"):
                    f.write(str(content) + "\n\n")
                elif content.startswith("reports/") and "Rows:" in content:
                    for line in content.strip().splitlines()[:3]:
                        f.write(str(line) + "  \n")
                    f.write("\n")
                elif content.startswith("reports/"):
                    f.write("Saved: `" + str(content) + "`\n\n")
                elif content == "No results found.":
                    f.write("0 rows returned\n\n")
                else:
                    lines = []
                    for l in content.strip().splitlines():
                        if l.strip():
                            lines.append(l)
                    rows = max(0, len(lines) - 1)
                    row_label = "row"
                    if rows != 1:
                        row_label = "rows"
                    f.write(str(rows) + " " + row_label + " returned\n\n")
                    if lines:
                        f.write(str(lines[0][:200]) + "\n\n")

            elif class_name == "AIMessage":
                content = getattr(msg, "content", "") or ""
                tool_calls = getattr(msg, "tool_calls", []) or []

                for tc in tool_calls:
                    name = tc.get("name", "")
                    args = tc.get("args", {})
                    f.write("### " + name + "\n\n")
                    if "query" in name.lower():
                        query = args.get("query", "")
                        f.write("```sql\n" + query + "\n```\n\n")
                    elif "report" in name.lower():
                        f.write("title: " + str(args.get("title", "")) + "\n\n")
                    else:
                        f.write("args: " + json.dumps(args)[:200] + "\n\n")

                if content:
                    f.write("## Response\n\n" + str(content) + "\n\n")

        if usage:
            f.write("---\n\n")
            f.write("**Tokens:** " + str(usage.get("total_tokens", 0)) + "  \n")
            cost_str = "{:.6f}".format(usage.get("cost_usd", 0))
            f.write("**Cost:** $" + cost_str + "\n")
        f.write("\n*Generated by Vetlog AI Agent*\n")

    return filename


def _sse(payload: dict) -> str:
    """Format a dict as a Server-Sent-Events `data:` line."""
    return f"data: {json.dumps(payload)}\n\n"


def _tool_output_str(raw_output) -> str:
    """Normalise a tool's raw output into a plain string."""
    if hasattr(raw_output, "content"):
        output = raw_output.content or ""
        if isinstance(output, list):
            parts = []
            for b in output:
                if isinstance(b, dict):
                    parts.append(b.get("text", ""))
                else:
                    parts.append(str(b))
            output = " ".join(parts)
        return output
    if isinstance(raw_output, str):
        return raw_output
    return str(raw_output)


def _iter_chunk_texts(content) -> list[str]:
    """Extract plain text pieces from a streaming chunk's content."""
    texts: list[str] = []
    if isinstance(content, str):
        if content:
            texts.append(content)
    elif isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                t = block.get("text", "")
                if t:
                    texts.append(t)
    return texts


# In-memory usage accumulator
_usage = {
    "total_requests": 0,
    "total_input_tokens": 0,
    "total_output_tokens": 0,
    "total_tokens": 0,
    "total_cost_usd": 0.0,
}


def extract_content(message) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    parts = []
    for block in content:
        if isinstance(block, str):
            parts.append(block)
        else:
            parts.append(block.get("text", ""))
    return " ".join(parts)


def extract_usage(messages: list) -> TokenUsage:
    total_input = 0
    total_output = 0
    for message in messages:
        metadata = getattr(message, "usage_metadata", None)
        if metadata is None:
            continue
        total_input += metadata.get("input_tokens", 0)
        total_output += metadata.get("output_tokens", 0)

    input_cost = (total_input / 1000) * INPUT_TOKEN_PRICE_PER_1K
    output_cost = (total_output / 1000) * OUTPUT_TOKEN_PRICE_PER_1K
    total_cost = round(input_cost + output_cost, 6)

    return TokenUsage(
        input_tokens=total_input,
        output_tokens=total_output,
        total_tokens=total_input + total_output,
        cost_usd=total_cost,
    )


def accumulate_usage(usage: TokenUsage, provider: str = "unknown"):
    _usage["total_requests"] += 1
    _usage["total_input_tokens"] += usage.input_tokens
    _usage["total_output_tokens"] += usage.output_tokens
    _usage["total_tokens"] += usage.total_tokens
    _usage["total_cost_usd"] += usage.cost_usd
    
    agent_tokens_total.labels(provider=provider, token_type="input").inc(usage.input_tokens)
    agent_tokens_total.labels(provider=provider, token_type="output").inc(usage.output_tokens)
    agent_cost_usd_total.labels(provider=provider).inc(usage.cost_usd)
    
    print(
        f"[usage] req #{_usage['total_requests']} "
        f"in={usage.input_tokens} out={usage.output_tokens} "
        f"cost=${usage.cost_usd:.6f} | "
        f"session total=${_usage['total_cost_usd']:.4f}"
    )


def find_report_path(messages: list) -> str | None:
    for message in messages:
        if type(message).__name__ != "ToolMessage":
            continue
        content = getattr(message, "content", "")
        if (
            isinstance(content, str)
            and content.startswith("reports/")
            and content.endswith(".md")
        ):
            return content
    return None


def find_table_path(messages: list) -> str | None:
    """Find the file path from a query_to_inline_table tool call.

    The tool's output looks like:
        reports/query_2025-06-30_143022.md
        Rows: 150
        Title: All Donations from June

    We extract just the first line (the path).
    """
    for message in messages:
        if type(message).__name__ != "ToolMessage":
            continue
        content = getattr(message, "content", "")
        if (
            isinstance(content, str)
            and content.startswith("reports/")
            and "Rows:" in content
        ):
            return content.splitlines()[0].strip()
    return None


def extract_steps(messages: list) -> list[AgentStep]:
    steps = []
    for message in messages:
        class_name = type(message).__name__
        if class_name == "AIMessage":
            tool_calls = getattr(message, "tool_calls", []) or []
            for tc in tool_calls:
                tool_name = tc.get("name", "")
                tool_args = tc.get("args", {})
                if tool_name == "execute_sql_query":
                    query = tool_args.get("query", "").strip()
                    if len(query) > 120:
                        short_query = query[:120] + "…"
                    else:
                        short_query = query
                    steps.append(AgentStep(label="Running SQL", detail=short_query))
                elif tool_name == "query_to_inline_table":
                    query = tool_args.get("query", "").strip()
                    if len(query) > 120:
                        short_query = query[:120] + "…"
                    else:
                        short_query = query
                    steps.append(
                        AgentStep(label="Querying full dataset", detail=short_query)
                    )
                elif tool_name == "generate_static_report":
                    title = tool_args.get("title", "")
                    report_type = tool_args.get("report_type", "")
                    if title:
                        detail = report_type + ": " + title
                    else:
                        detail = report_type
                    steps.append(AgentStep(label="Generating report", detail=detail))
                elif tool_name == "generate_dynamic_report":
                    title = tool_args.get("title", "")
                    steps.append(AgentStep(label="Generating report", detail=title))
                else:
                    steps.append(
                        AgentStep(
                            label=f"Calling {tool_name}", detail=str(tool_args)[:120]
                        )
                    )
        elif class_name == "ToolMessage":
            content = getattr(message, "content", "") or ""
            if isinstance(content, str) and content.startswith("Error:"):
                steps.append(AgentStep(label="Tool call failed", detail=content[:120]))
            elif (
                isinstance(content, str)
                and content.startswith("reports/")
                and "Rows:" in content
            ):
                first_line = content.splitlines()[0].strip()
                steps.append(AgentStep(label="Table saved", detail=first_line))
            elif isinstance(content, str) and content.startswith("reports/"):
                steps.append(AgentStep(label="Report saved", detail=content))
            else:
                lines = []
                for l in content.strip().splitlines():
                    if l.strip():
                        lines.append(l)
                row_count = max(0, len(lines) - 1)
                if lines:
                    preview = lines[0][:80]
                else:
                    preview = ""
                row_label = "row"
                if row_count != 1:
                    row_label = "rows"
                label = str(row_count) + " " + row_label + " returned"
                steps.append(AgentStep(label=label, detail=preview))
    return steps


from app.database import get_session


def _get_agent_for_user(user_id: int | None, db: Session):
    if user_id is None:
        raise HTTPException(
            status_code=400,
            detail="User ID is required.",
        )

    settings = (
        db.query(UserSetting)
        .filter(UserSetting.user_id == user_id)
        .order_by(desc(UserSetting.updated_at))
        .first()
    )
    if not settings or not settings.api_key:
        raise HTTPException(
            status_code=400,
            detail=(
                "No LLM settings configured. "
                "Open Settings and set up your provider and API key first."
            ),
        )

    api_key = decrypt_api_key(settings.api_key)
    if not api_key:
        raise HTTPException(
            status_code=400,
            detail=(
                "No LLM settings configured. "
                "Open Settings and set up your provider and API key first."
            ),
        )

    return initialize_agent(
        user_config={
            "provider": settings.provider,
            "model": settings.model,
            "api_key": api_key,
        }
    )


@router.post("/chat/", response_model=ChatResponse)
def chat_endpoint(payload: ChatRequest, db: Session = Depends(get_session)):
    chat_requests_total.labels(stream="false").inc()
    with chat_request_duration_seconds.labels(stream="false").time():
        try:
            agent = _get_agent_for_user(payload.user_id, db)
            config = {"configurable": {"thread_id": payload.thread_id}, "recursion_limit": 100}
            result = agent.invoke({"messages": [("user", payload.message)]}, config=config)
            messages = result["messages"]
            last_message = messages[-1]

            response_text = extract_content(last_message)
            usage = extract_usage(messages)
            
            user_settings = db.query(UserSetting).filter(UserSetting.user_id == payload.user_id).order_by(desc(UserSetting.updated_at)).first()
            provider = user_settings.provider if user_settings else "unknown"
            accumulate_usage(usage, provider)
            
            if usage:
                usage_dump = usage.model_dump()
            else:
                usage_dump = None

            if payload.user_id is not None:
                thread_name = payload.message[:80]
                report_path = find_report_path(messages)
                table_path = find_table_path(messages)
                turn = logging_turns(
                    db,
                    user_id=payload.user_id,
                    thread_id=payload.thread_id,
                    thread_name=thread_name,
                    role="user",
                    content=payload.message,
                )
                logging_turns(
                    db,
                    user_id=payload.user_id,
                    thread_id=payload.thread_id,
                    thread_name=thread_name,
                    role="assistant",
                    content=response_text,
                    report_path=report_path,
                    table_path=table_path,
                )
                if turn == 0:
                    try:
                        config_data = _get_user_config(payload.user_id, db)
                        if config_data:
                            title = generate_thread_title(payload.message, response_text, config_data)
                            update_thread_names(db, payload.user_id, payload.thread_id, title)
                    except Exception:
                        pass
            _write_trace_log(
                payload.thread_id,
                payload.message,
                messages,
                usage_dump,
            )
            steps = extract_steps(messages)

            return ChatResponse(
                response=response_text,
                thread_id=payload.thread_id,
                usage=usage,
                report_path=report_path,
                table_path=table_path,
                steps=steps,
            )
        except Exception as e:
            chat_errors_total.labels(error_type=type(e).__name__).inc()
            raise


@router.post("/chat/stream/")
async def chat_stream(payload: ChatRequest, db: Session = Depends(get_session)):
    async def event_generator():
        chat_requests_total.labels(stream="true").inc()
        chat_active_sse_connections.inc()
        start_time = time.time()
        
        report_path = None
        table_path = None
        total_input = 0
        total_output = 0
        trace_lines: list[str] = []  # collected for trace log
        response_text: list[str] = []

        try:
            try:
                agent = _get_agent_for_user(payload.user_id, db)
            except HTTPException as exc:
                chat_errors_total.labels(error_type=type(exc).__name__).inc()
                yield _sse({"type": "error", "message": exc.detail})
                return

            config = {"configurable": {"thread_id": payload.thread_id}, "recursion_limit": 100}

            async for event in agent.astream_events(
                {"messages": [("user", payload.message)]},
                config=config,
                version="v2",
            ):
                kind = event["event"]

                if kind == "on_tool_start":
                    tool_name = event.get("name", "")
                    if tool_name == "execute_sql_query":
                        tool_input = event.get("data", {}).get("input", {}) or {}
                        query = tool_input.get("query", "")
                        trace_lines.append(
                            f"### execute_sql_query\n\n```sql\n{query}\n```\n\n"
                        )
                        yield _sse(
                            {
                                "type": "step",
                                "label": "Querying database",
                                "detail": query[:120],
                            }
                        )
                    elif tool_name == "query_to_inline_table":
                        tool_input = event.get("data", {}).get("input", {}) or {}
                        query = tool_input.get("query", "")
                        trace_lines.append(
                            f"### query_to_inline_table\n\n```sql\n{query}\n```\n\n"
                        )
                        yield _sse(
                            {
                                "type": "step",
                                "label": "Querying full dataset",
                                "detail": query[:120],
                            }
                        )
                    elif tool_name == "generate_static_report":
                        tool_input = event.get("data", {}).get("input", {}) or {}
                        title = tool_input.get("title", "")
                        trace_lines.append(f"### generate_static_report\n\n{title}\n\n")
                        yield _sse(
                            {
                                "type": "step",
                                "label": "Generating report",
                                "detail": title,
                            }
                        )
                    elif tool_name == "generate_dynamic_report":
                        tool_input = event.get("data", {}).get("input", {}) or {}
                        title = tool_input.get("title", "")
                        trace_lines.append(
                            f"### generate_dynamic_report\n\n{title}\n\n"
                        )
                        yield _sse(
                            {
                                "type": "step",
                                "label": "Generating report",
                                "detail": title,
                            }
                        )
                    else:
                        trace_lines.append(f"### {tool_name}\n\n")
                        yield _sse(
                            {
                                "type": "step",
                                "label": f"Running {tool_name}",
                                "detail": "",
                            }
                        )

                elif kind == "on_tool_end":
                    output = _tool_output_str(event.get("data", {}).get("output", ""))

                    if output.startswith("Error:"):
                        if output.startswith("Error: "):
                            err_detail = output[7:]
                        else:
                            err_detail = ""
                        trace_lines.append(f"**Error:** {err_detail[:200]}\n\n")
                        yield _sse(
                            {
                                "type": "step",
                                "label": "Query failed",
                                "detail": err_detail[:120],
                            }
                        )
                    elif output.startswith("reports/") and "Rows:" in output:
                        table_path = output.splitlines()[0].strip()
                        split_lines = output.splitlines()
                        if len(split_lines) > 1:
                            rows_info = split_lines[1]
                        else:
                            rows_info = ""
                        trace_lines.append(
                            "Saved: `" + table_path + "`\n\nRows: " + rows_info + "\n\n"
                        )
                        yield _sse(
                            {"type": "step", "label": "Table saved", "detail": ""}
                        )
                    elif output.startswith("reports/"):
                        report_path = output
                        trace_lines.append(f"Saved: `{output}`\n\n")
                        yield _sse(
                            {"type": "step", "label": "Report saved", "detail": ""}
                        )
                    elif output == "No results found.":
                        trace_lines.append(f"0 rows returned\n\n")
                        yield _sse(
                            {"type": "step", "label": "0 rows returned", "detail": ""}
                        )
                    else:
                        lines = []
                        for l in output.strip().splitlines():
                            if l.strip():
                                lines.append(l)
                        row_count = max(0, len(lines) - 1)
                        row_label = "row"
                        if row_count != 1:
                            row_label = "rows"
                        label = str(row_count) + " " + row_label + " returned"
                        trace_lines.append(
                            str(row_count) + " " + row_label + " returned\n\n"
                        )
                        yield _sse({"type": "step", "label": label, "detail": ""})

                elif kind == "on_chat_model_stream":
                    chunk = event.get("data", {}).get("chunk")
                    if chunk is None:
                        continue
                    # Skip chunks that only carry tool-call deltas — we want text.
                    if getattr(chunk, "tool_call_chunks", None):
                        continue
                    for t in _iter_chunk_texts(getattr(chunk, "content", "")):
                        response_text.append(t)
                        yield _sse({"type": "chunk", "text": t})

                elif kind == "on_chat_model_end":
                    meta = event.get("data", {}).get("output")
                    if meta:
                        usage_meta = getattr(meta, "usage_metadata", None)
                    else:
                        usage_meta = None
                    if usage_meta:
                        total_input += usage_meta.get("input_tokens", 0)
                        total_output += usage_meta.get("output_tokens", 0)

        except Exception as exc:
            chat_errors_total.labels(error_type=type(exc).__name__).inc()
            trace_text = "".join(response_text).strip()
            try:
                _write_trace_from_parts(
                    thread_id=payload.thread_id,
                    user_message=payload.message,
                    trace_lines=trace_lines,
                    response_text=trace_text,
                    error=traceback.format_exc(),
                )
            except Exception:
                pass
            yield _sse({"type": "error", "message": str(exc)})
            return
        finally:
            duration = time.time() - start_time
            chat_request_duration_seconds.labels(stream="true").observe(duration)
            chat_active_sse_connections.dec()

        input_cost = (total_input / 1000) * INPUT_TOKEN_PRICE_PER_1K
        output_cost = (total_output / 1000) * OUTPUT_TOKEN_PRICE_PER_1K
        usage = {
            "input_tokens": total_input,
            "output_tokens": total_output,
            "total_tokens": total_input + total_output,
            "cost_usd": round(input_cost + output_cost, 6),
        }
        
        user_settings = db.query(UserSetting).filter(UserSetting.user_id == payload.user_id).order_by(desc(UserSetting.updated_at)).first()
        provider = user_settings.provider if user_settings else "unknown"
        accumulate_usage(TokenUsage(**usage), provider)

        trace_text = "".join(response_text).strip()
        _write_trace_from_parts(
            thread_id=payload.thread_id,
            user_message=payload.message,
            trace_lines=trace_lines,
            response_text=trace_text,
            usage=usage,
        )

        if payload.user_id is not None:
            thread_name = payload.message[:80]
            turn = logging_turns(
                db,
                user_id=payload.user_id,
                thread_id=payload.thread_id,
                thread_name=thread_name,
                role="user",
                content=payload.message,
            )
            logging_turns(
                db,
                user_id=payload.user_id,
                thread_id=payload.thread_id,
                thread_name=thread_name,
                role="assistant",
                content=trace_text,
                report_path=report_path,
                table_path=table_path,
            )
            if turn == 0:
                try:
                    config = _get_user_config(payload.user_id, db)
                    if config:
                        title = generate_thread_title(payload.message, trace_text, config)
                        update_thread_names(db, payload.user_id, payload.thread_id, title)
                except Exception:
                    pass

        yield _sse(
            {
                "type": "done",
                "thread_id": payload.thread_id,
                "report_path": report_path,
                "table_path": table_path,
                "usage": usage,
            }
        )

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@router.get("/usage/", response_model=UsageStats)
def usage_stats():
    pricing_is_configured = (
        INPUT_TOKEN_PRICE_PER_1K > 0 or OUTPUT_TOKEN_PRICE_PER_1K > 0
    )
    return UsageStats(
        **_usage,
        pricing_configured=pricing_is_configured,
    )
