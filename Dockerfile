# ──────────────────────────────────────────────────────────
# Multi-stage Dockerfile for production-grade deployment
# ──────────────────────────────────────────────────────────
#
# WHY MULTI-STAGE BUILD?
# - Stage 1 (builder): installs dependencies (may need build tools)
# - Stage 2 (runtime): copies only what's needed to run
# - Result: smaller image (~100MB vs ~500MB), smaller attack surface
#
# WHY python:3.12-slim?
# - Debian-based for compatibility (Alpine has musl issues with some packages)
# - "slim" strips docs, man pages, and dev tools → smaller image
# - Official Python image = security patches, proper Python config
#

# ── Stage 1: Builder ──────────────────────────────────────
FROM python:3.12-slim AS builder

WORKDIR /build

# Install pip dependencies into a virtual environment
# WHY venv? Keeps dependencies isolated and makes COPY to runtime stage clean
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Copy ONLY dependency file first (Docker layer caching optimization)
# If pyproject.toml hasn't changed, this layer is cached = faster rebuilds
COPY pyproject.toml ./

# Install production dependencies only (no dev dependencies)
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir .

# ── Stage 2: Runtime ──────────────────────────────────────
FROM python:3.12-slim AS runtime

# Security: run as non-root user
# WHY? If the app is compromised, the attacker has limited permissions
RUN groupadd --gid 1000 appuser && \
    useradd --uid 1000 --gid appuser --shell /bin/bash --create-home appuser

WORKDIR /app

# Copy the virtual environment from builder stage
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

# Copy application code
COPY app/ ./app/

# Set Python to not buffer stdout/stderr
# WHY? Without this, logs may not appear in Docker/k8s until the buffer is flushed
ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

# Switch to non-root user
USER appuser

# Expose the application port
EXPOSE 8000

# Health check for Docker / Docker Compose
# WHY? Docker can automatically restart unhealthy containers
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1

# Run with Uvicorn
# --workers 1: single worker (use multiple in k8s with HPA instead)
# --host 0.0.0.0: listen on all interfaces (required in Docker)
# --access-log: enable access logging
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--access-log"]
