# 🚦 Production-Grade Rate Limiter Service

A highly scalable, production-ready Rate Limiting Microservice built with **FastAPI** and **Redis**. Designed to protect downstream APIs from abuse, manage tiered access limits via API Keys, and provide real-time observability.

![Python](https://img.shields.io/badge/Python-3.11+-blue.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115.0-009688.svg)
![Redis](https://img.shields.io/badge/Redis-hiredis-dc382d.svg)
![Streamlit](https://img.shields.io/badge/Streamlit-UI-FF4B4B.svg)
![Prometheus](https://img.shields.io/badge/Metrics-Prometheus-e6522c.svg)

---

## 🚀 Features

- **Multiple Algorithms (Strategy Pattern):** Easily switch between Fixed Window, Sliding Window Counter, and Token Bucket (Lua script atomicity).
- **Tiered Rate Limits:** Assign custom limits (e.g., Free vs. Premium) securely tied to API keys.
- **API Key Management:** Admin-protected CRUD (`/api/keys`) endpoints to generate, list, and revoke keys instantly using Redis hashes.
- **Fail-Closed Degradation:** Automatically blocks traffic (`503 Service Unavailable`) if Redis goes down, prioritizing system safety over availability.
- **Prometheus Metrics:** Native `/metrics` endpoint tracking allowed, rejected, and errored requests, plus check latency histograms.
- **Streamlit Testing Dashboard:** A built-in graphical UI to instantly test rate limits, view live metrics, and manage keys.
- **Docker Compose Ready:** One command spins up the API, UI, and Redis.
- **RFC-Compliant Headers:** Returns standard `X-RateLimit-*` and `Retry-After` HTTP headers.

---

## 🏗 Architecture & Flow

```mermaid
flowchart TB
    Client([Client]) -->|HTTP Request| Nginx[Nginx Reverse Proxy]
    Nginx -->|X-Forwarded-For| MW[Rate Limiter Middleware]
    
    MW -->|1. Extract client ID| ID[Client Identifier IP / API Key]
    MW -->|2. Validate API key| AKS[API Key Service]
    MW -->|3. Get tier limits| CFG[Tier Config]
    MW -->|4. Check rate limit| ALG[Algorithm Strategy]
    ALG <-->|Atomic ops / Lua| Redis[(Redis)]
    AKS <-->|Key metadata| Redis
    
    MW -->|Allowed ✅| Handler[Route Handler]
    MW -->|Rejected 🚫| R429[429 + Retry-After]
    MW -->|Invalid Key 🔑| R401[401 Unauthorized]
    
    MW -->|Metrics| Prom[Prometheus Counters]
    Handler --> Response([Response w/ Rate Limit Headers])
```

---

## 🛠 Tech Stack

- **Core:** Python 3.12, FastAPI, Uvicorn
- **Data Store:** Redis 7 (Async operations & Lua scripting via `hiredis`)
- **Testing UI:** Streamlit
- **Observability:** Prometheus Client, Structlog (JSON structured logging)
- **Deployment:** Docker, Docker Compose
- **Testing:** Pytest, Fakeredis

---

## ⚙️ Algorithms Explained

| Algorithm | Mechanism | Best For |
|---|---|---|
| **Fixed Window** | `INCR` + `EXPIRE`. Resets at fixed clock boundaries. | Simple APIs. Vulnerable to 2x burst at window edges. |
| **Sliding Window** *(Default)* | Weighted blend of current & previous windows. | Smooth traffic shaping. Used by Cloudflare & Stripe. |
| **Token Bucket** | Atomic Lua Check-and-Deduct. | APIs that want to safely allow short burst traffic. |

---

## 🚦 Quick Start (Docker)

The fastest way to run the service, database, and UI together:

```bash
# 1. Clone the repository
git clone https://github.com/yourusername/rate-limiter.git
cd rate-limiter

# 2. Copy the environment config
cp .env.example .env

# 3. Start everything
docker compose up --build
```

**Services Started:**
- **FastAPI Core:** [http://localhost:8000/docs](http://localhost:8000/docs) (Swagger UI)
- **Testing Dashboard (Streamlit):** [http://localhost:8501](http://localhost:8501)
- **Redis Node:** `localhost:6379`
- **Prometheus Metrics:** [http://localhost:8000/metrics](http://localhost:8000/metrics)

---

## 💻 Local Development (Without Docker)

If you have Redis running locally and want to develop the Python app:

```bash
python3 -m venv .venv
source .venv/bin/activate

# Install with dev and ui optional dependencies
pip install -e ".[dev,ui]"

# Run tests
pytest tests/ -v --cov=app --cov-report=term-missing

# Run the API
uvicorn app.main:app --reload

# In another terminal, run the UI
streamlit run ui/app.py
```

---

## 🔑 API Key Management

The system supports tiered rate-limiting via API keys. By default, requests without a key use the **Free** limits tied to their IP address. Keys are managed securely via Redis hashes (Stripe pattern).

**1. Create a Premium Key (Admin only)**
```bash
curl -X POST http://localhost:8000/api/keys \
  -H "X-Admin-Key: admin-secret-key-change-me" \
  -H "Content-Type: application/json" \
  -d '{"name": "Internal Service A", "tier": "premium"}'
```

**2. Verify a Key (Public endpoint for SDKs)**
```bash
curl -X GET http://localhost:8000/api/keys/verify \
  -H "X-Api-Key: sk_live_yourkeyhere"
```

**3. Use the Key to bypass IP limits**
```bash
curl -v -H "X-Api-Key: sk_live_yourkeyhere" http://localhost:8000/api/demo
```

---

## 🛡️ Integrating with Other Microservices (Decision Engine)

This service is built to act as a **standalone authorization decision engine** for your other microservices (Node.js, Go, Django, etc.). It provides an ultra-fast `/api/check` endpoint that downstream services or API Gateways (like Envoy or Nginx) can call to verify limits.

**How your other applications call this service:**
```bash
curl -X POST http://localhost:8000/api/check \
  -H "X-Internal-Key: admin-secret-key-change-me" \
  -H "Content-Type: application/json" \
  -d '{"client_id": "user_12345", "tier": "premium"}'
```

**Responses:**
- `200 OK` → Proceed to process the user's request.
- `429 Too Many Requests` → Block the user's request.
Both responses will include `X-RateLimit-*` and `Retry-After` headers that your service can easily forward to the original client!

---

## 📊 Environment Variables

Key parameters you can control via `.env`:

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | `redis://redis:6379/0` | Async Redis connection URI |
| `RATE_LIMIT_ALGORITHM` | `sliding_window` | Algorithm selection (`fixed_window`, `token_bucket`, etc.) |
| `RATE_LIMIT_FAIL_MODE` | `closed` | `closed` (deny traffic if Redis down) or `open` (allow traffic) |
| `ADMIN_API_KEY` | `admin-secret-key...` | Master key to create/revoke user API keys |
| `RATE_LIMIT_TIER_FREE_LIMIT` | `10` | Number of requests allowed per window (Free Tier) |
| `RATE_LIMIT_TIER_PREMIUM_LIMIT`| `100` | Number of requests allowed per window (Premium Tier) |

---

## 🏗️ Repo Structure

```text
Rate-Limitter/
├── app/
│   ├── algorithms/       # Rate limiting strategy implementations
│   ├── middleware/       # Excecuting limits, api keys, metrics & fail-modes
│   ├── routers/          # API endpoints (health, demo, keys, metrics)
│   ├── utils/            # Key generation, Redis CRUD services
│   ├── config.py         # Centralized typed environment configs
│   ├── dependencies.py   # Redis Connection Pooling & DI
│   └── main.py           # FastAPI entrypoint 
├── ui/                 
│   └── app.py            # Streamlit Testing Dashboard
├── tests/                # 40+ unit & integration tests
├── Dockerfile            # Multi-stage production FastAPI build
├── Dockerfile.ui         # Streamlit build
└── docker-compose.yml    # Development environment
```

---

## 🧾 License
This project is licensed under the MIT License.
