# Vetlog AI — High-Level System Architecture & Design
**Course:** Enterprise Software Development (Fall 2026)  
**System Scope:** Dual Call-Path Ingestion (REST & gRPC), Shared SQLite WAL Concurrency, and 3-Pillar Observability  

---

## 1. High-Level Architecture Diagram

```mermaid
flowchart TB
    %% Styling Classes
    classDef clientStyle fill:#e0e7ff,stroke:#4338ca,stroke-width:2px,color:#1e1b4b
    classDef restStyle fill:#dbeafe,stroke:#1d4ed8,stroke-width:2px,color:#1e3a8a
    classDef grpcStyle fill:#d1fae5,stroke:#047857,stroke-width:2px,color:#064e3b
    classDef dbStyle fill:#fef3c7,stroke:#b45309,stroke-width:2px,color:#78350f
    classDef obsStyle fill:#fce7f3,stroke:#be185d,stroke-width:2px,color:#831843
    classDef agentStyle fill:#f3e8ff,stroke:#7e22ce,stroke-width:2px,color:#581c87

    %% -------------------------------------------------------------
    %% 1. Ingress & Client Tier
    %% -------------------------------------------------------------
    subgraph Clients ["1. Ingress Clients & Edge Callers"]
        WA["WhatsApp Webhook Extension<br/>(Browser Content Script)"]:::clientStyle
        UI["Veterinary React Frontend<br/>(Vite • Port 5173)"]:::clientStyle
        ResilientClient["Resilient HTTP Client<br/>(Timeout • Backoff • Circuit Breaker)"]:::clientStyle
        GRPCClient["Python gRPC Client<br/>(HTTP/2 • Deadlines • Trace Metadata)"]:::clientStyle
    end

    %% -------------------------------------------------------------
    %% 2. Processing Engine (Dual Call-Path)
    %% -------------------------------------------------------------
    subgraph Gateway ["2. Modernized REST Gateway (FastAPI • Port 8000)"]
        direction TB
        LogMid["Logging & Trace Middleware<br/>(X-Request-ID Context Injector)"]:::restStyle
        Limiter["Rate Limiter<br/>(Slowapi • 30 req/min • 429 Retry-After)"]:::restStyle
        Idempotency["Idempotency Engine<br/>(SHA-256 Hash • X-Cache-Lookup HIT/MISS)"]:::restStyle
        Router["Message Ingestion Router<br/>(POST /api/v1/messages/batch)"]:::restStyle
        
        LogMid --> Limiter --> Idempotency --> Router
    end

    subgraph GRPCService ["3. Standalone gRPC Microservice (Port 50051)"]
        direction TB
        Interceptor["gRPC Server Interceptors<br/>(Trace Metadata Extraction • Metrics Timing)"]:::grpcStyle
        Servicer["IngestionService Servicer<br/>(IngestMessages RPC • Status Parity)"]:::grpcStyle
        GRPCExporter["Embedded Prometheus Exporter<br/>(Port 9092)"]:::grpcStyle
        
        Interceptor --> Servicer
    end

    subgraph CoreAgent ["4. Clinical Intelligence"]
        Agent["LangGraph AI Agent Engine<br/>(Entity Extraction • SOAP Summarizer)"]:::agentStyle
    end

    %% -------------------------------------------------------------
    %% 3. Persistence & Concurrency
    %% -------------------------------------------------------------
    subgraph Persistence ["5. Shared Storage Layer (vetlog.db)"]
        DB[("SQLite Database<br/>PRAGMA journal_mode=WAL<br/>PRAGMA busy_timeout=5000")]:::dbStyle
        Tables["Tables:<br/>• raw_messages<br/>• idempotency_records<br/>• conversations<br/>• users / reports"]:::dbStyle
        DB --- Tables
    end

    %% -------------------------------------------------------------
    %% 4. Observability Pipeline
    %% -------------------------------------------------------------
    subgraph LoggingPipeline ["6. Distributed Logging & Tracing"]
        direction TB
        AppLogs["JSONL Logs<br/>(logs/app.jsonl & logs/grpc.jsonl)"]:::obsStyle
        Filebeat["Filebeat 8.15<br/>(Log Shipper)"]:::obsStyle
        ES["Elasticsearch 8.15<br/>(Port 9200)"]:::obsStyle
        Kibana["Kibana 8.15<br/>(Port 5601 • Tracing & Search)"]:::obsStyle
        
        AppLogs --> Filebeat --> ES --> Kibana
    end

    subgraph MetricsPipeline ["7. Metrics & Comparative Dashboarding"]
        direction TB
        Prometheus["Prometheus Server<br/>(Port 9090 • Scrapes :8000 & :9092)"]:::obsStyle
        Grafana["Grafana 11<br/>(Port 3000)"]:::obsStyle
        Dash1["Dashboard 1: System Health & RED"]:::obsStyle
        Dash2["Dashboard 2: HTTP vs gRPC Comparison"]:::obsStyle
        
        Prometheus --> Grafana
        Grafana --- Dash1
        Grafana --- Dash2
    end

    %% -------------------------------------------------------------
    %% Connections & Flows
    %% -------------------------------------------------------------
    %% REST Calls
    WA -->|"HTTP JSON"| LogMid
    UI -->|"HTTP JSON"| LogMid
    ResilientClient -->|"POST /batch<br/>Idempotency-Key"| LogMid

    %% gRPC Calls
    GRPCClient -->|"gRPC Protobuf<br/>Deadline=2.0s"| Interceptor

    %% Storage Connections
    Router -->|"Commit Batch"| DB
    Servicer -->|"Commit Batch"| DB
    Router -.->|"Trigger Context"| Agent
    Agent -->|"Checkpoints"| DB

    %% Observability Connections
    Router -.->|"Structured JSON"| AppLogs
    Servicer -.->|"Structured JSON"| AppLogs
    Router -.->|"Metrics (:8000)"| Prometheus
    GRPCExporter -.->|"Metrics (:9092)"| Prometheus
```

---

## 2. Component Architecture Mapping

| Layer | Component | Port / Interface | Key Responsibility |
| :--- | :--- | :--- | :--- |
| **Ingress** | `WhatsApp Webhook` | REST HTTP | Scrapes unstructured clinical chats from WhatsApp Web. |
| **Ingress** | `Resilient HTTP Client` | Script | Employs 1.5s timeout, exponential backoff with jitter, and 3-state Circuit Breaker. |
| **Ingress** | `Python gRPC Caller` | Channel `:50051` | Executes typed RPC calls over HTTP/2 with trace metadata propagation. |
| **Ingress** | `React Frontend` | Port `:5173` | Clinical staff UI for message auditing and veterinary care plans. |
| **Gateway** | `FastAPI Backend` | Port `:8000` | Token-bucket rate limiting (30 req/min), idempotency deduplication, OpenAPI 3.1. |
| **Microservice** | `grpc-service` | Port `:50051` | Standalone container executing `IngestionService.IngestMessages` with binary Protobuf. |
| **AI Domain** | `LangGraph Agent` | Internal | Extracts veterinary vitals and structures SOAP clinical notes. |
| **Persistence** | `SQLite WAL` | File Volume | Non-blocking concurrent multi-process writes via `PRAGMA journal_mode=WAL`. |
| **Telemetry** | `ELK Stack` | Ports `:9200`, `:5601` | Ingests and indexes structured JSON logs with `X-Request-ID` correlation. |
| **Telemetry** | `Prometheus & Grafana` | Ports `:9090`, `:3000` | Scrapes HTTP (:8000) and gRPC (:9092) to render side-by-side comparative panels. |

---

## 3. The Dual Call-Path Design Pattern

```
                       [ Incoming Clinical Traffic ]
                                     │
                 ┌───────────────────┴───────────────────┐
                 ▼ (North-South Traffic)                 ▼ (East-West Traffic)
      ┌──────────────────────────────┐        ┌──────────────────────────────┐
      │     HTTP / REST Ingestion    │        │       gRPC Microservice      │
      │   POST /api/v1/messages/batch│        │      IngestMessages (RPC)    │
      ├──────────────────────────────┤        ├──────────────────────────────┤
      │ • Universal Webhook Ingress  │        │ • High-Throughput Pipelines  │
      │ • Human-Readable JSON (480B) │        │ • Compact Protobuf (473B)    │
      │ • Slowapi Rate Limiting (429)│        │ • Multiplexed HTTP/2 Streams │
      │ • Browser & DevTools Native  │        │ • Strict Compile-Time Schema │
      └──────────────┬───────────────┘        └──────────────┬───────────────┘
                     │                                       │
                     └───────────────────┬───────────────────┘
                                         ▼
                            ┌────────────────────────┐
                            │   Shared SQLite (WAL)  │
                            │  Non-blocking Storage  │
                            └────────────────────────┘
```
