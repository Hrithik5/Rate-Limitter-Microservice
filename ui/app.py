"""
Streamlit Testing UI for the Rate Limiter Service.

A single-page, minimal but functional UI for:
1. Testing rate limiting (fire requests, see results)
2. Managing API keys (create, list, revoke)
3. Viewing Prometheus metrics dashboard (live counters)

USAGE:
    streamlit run ui/app.py
"""

import os
import time
from datetime import datetime

import httpx
import streamlit as st

# ── Page Config ────────────────────────────────────────────
st.set_page_config(
    page_title="Rate Limiter — Testing Dashboard",
    page_icon="🚦",
    layout="wide",
)

# ── Constants ──────────────────────────────────────────────
# API_BASE_URL env var is set in Docker Compose (http://app:8000)
# Falls back to localhost for local development without Docker
DEFAULT_BASE_URL = os.environ.get("API_BASE_URL", "http://localhost:8000")
DEFAULT_ADMIN_KEY = "admin-secret-key-change-me"

# ── Sidebar: Connection Settings ───────────────────────────
with st.sidebar:
    st.title("⚙️ Settings")
    base_url = st.text_input("API Base URL", value=DEFAULT_BASE_URL)
    admin_key = st.text_input("Admin Key", value=DEFAULT_ADMIN_KEY, type="password")

    st.divider()

    # Quick health check
    if st.button("🏥 Check Health"):
        try:
            r = httpx.get(f"{base_url}/health", timeout=5)
            data = r.json()
            if data.get("redis_connected"):
                st.success(f"✅ Healthy — Redis connected, algo: {data.get('algorithm')}")
            else:
                st.warning(f"⚠️ Degraded — Redis disconnected")
        except Exception as e:
            st.error(f"❌ Cannot reach service: {e}")

# ── Main Title ─────────────────────────────────────────────
st.title("🚦 Rate Limiter — Testing Dashboard")

# ── Three sections using tabs ──────────────────────────────
tab_test, tab_keys, tab_metrics = st.tabs([
    "🧪 Rate Limit Testing",
    "🔑 API Key Management",
    "📊 Metrics Dashboard",
])

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# TAB 1: Rate Limit Testing
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
with tab_test:
    st.subheader("Fire Requests & Observe Rate Limiting")

    col1, col2 = st.columns(2)
    with col1:
        num_requests = st.slider("Number of requests", min_value=1, max_value=50, value=15)
        endpoint = st.selectbox("Endpoint", ["/api/demo", "/api/info", "/api/demo/slow"])
    with col2:
        api_key_for_test = st.text_input(
            "API Key (optional)",
            placeholder="sk_live_... (leave empty for IP-based)",
        )
        delay_ms = st.slider("Delay between requests (ms)", min_value=0, max_value=500, value=0)

    if st.button("🚀 Fire Requests", type="primary", use_container_width=True):
        results = []
        progress = st.progress(0, text="Sending requests...")
        status_placeholder = st.empty()

        headers = {}
        if api_key_for_test:
            headers["X-Api-Key"] = api_key_for_test

        for i in range(num_requests):
            try:
                r = httpx.get(f"{base_url}{endpoint}", headers=headers, timeout=10)
                results.append({
                    "#": i + 1,
                    "Status": r.status_code,
                    "Limit": r.headers.get("x-ratelimit-limit", "—"),
                    "Remaining": r.headers.get("x-ratelimit-remaining", "—"),
                    "Reset (s)": r.headers.get("x-ratelimit-reset", "—"),
                    "Tier": r.headers.get("x-ratelimit-tier", "—"),
                    "Retry-After": r.headers.get("retry-after", "—"),
                })
            except Exception as e:
                results.append({"#": i + 1, "Status": f"ERR: {e}", "Limit": "—",
                                "Remaining": "—", "Reset (s)": "—", "Tier": "—", "Retry-After": "—"})

            progress.progress((i + 1) / num_requests, text=f"Sent {i + 1}/{num_requests}")
            if delay_ms > 0:
                time.sleep(delay_ms / 1000)

        progress.empty()

        # Summary
        allowed = sum(1 for r in results if r["Status"] == 200)
        rejected = sum(1 for r in results if r["Status"] == 429)
        unauthorized = sum(1 for r in results if r["Status"] == 401)
        errors = num_requests - allowed - rejected - unauthorized

        col_a, col_b, col_c, col_d = st.columns(4)
        col_a.metric("✅ Allowed", allowed)
        col_b.metric("🚫 Rejected (429)", rejected)
        col_c.metric("🔒 Unauthorized (401)", unauthorized)
        col_d.metric("❌ Errors", errors)

        # Results table
        st.dataframe(
            results,
            use_container_width=True,
            column_config={
                "Status": st.column_config.NumberColumn("Status", format="%d"),
            },
        )

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# TAB 2: API Key Management
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
with tab_keys:
    st.subheader("Create, List & Revoke API Keys")

    # ── Create Key ─────────────────────────────────────────
    with st.expander("➕ Create New API Key", expanded=True):
        c1, c2 = st.columns(2)
        with c1:
            key_name = st.text_input("Key Name", placeholder="My Test App")
        with c2:
            key_tier = st.selectbox("Tier", ["free", "premium"])

        if st.button("Create Key", use_container_width=True):
            if not key_name:
                st.warning("Please provide a key name.")
            else:
                try:
                    r = httpx.post(
                        f"{base_url}/api/keys",
                        json={"name": key_name, "tier": key_tier},
                        headers={"X-Admin-Key": admin_key},
                        timeout=5,
                    )
                    if r.status_code == 201:
                        data = r.json()
                        st.success("Key created successfully!")
                        st.code(data["key"], language=None)
                        st.caption("⚠️ Save this key now — it won't be shown again.")
                    elif r.status_code == 403:
                        st.error("❌ Invalid admin key.")
                    else:
                        st.error(f"Error {r.status_code}: {r.text}")
                except Exception as e:
                    st.error(f"Connection error: {e}")

    # ── List Keys ──────────────────────────────────────────
    st.divider()
    if st.button("🔄 Refresh Key List", use_container_width=True):
        try:
            r = httpx.get(
                f"{base_url}/api/keys",
                headers={"X-Admin-Key": admin_key},
                timeout=5,
            )
            if r.status_code == 200:
                data = r.json()
                if data["total"] == 0:
                    st.info("No API keys registered yet.")
                else:
                    st.caption(f"Total keys: {data['total']}")
                    for key_info in data["keys"]:
                        status_icon = "🟢" if key_info["active"] else "🔴"
                        with st.container(border=True):
                            kc1, kc2, kc3, kc4 = st.columns([3, 1, 1, 1])
                            kc1.text(f"{status_icon} {key_info['name']}  |  {key_info['key']}")
                            kc2.text(f"Tier: {key_info['tier']}")
                            kc3.text(f"Active: {key_info['active']}")
            elif r.status_code == 403:
                st.error("❌ Invalid admin key.")
            else:
                st.error(f"Error: {r.text}")
        except Exception as e:
            st.error(f"Connection error: {e}")

    # ── Revoke Key ─────────────────────────────────────────
    st.divider()
    with st.expander("🗑️ Revoke API Key"):
        revoke_key_input = st.text_input("Full API Key to Revoke", placeholder="sk_live_...")
        if st.button("Revoke Key", type="secondary"):
            if revoke_key_input:
                try:
                    r = httpx.delete(
                        f"{base_url}/api/keys/{revoke_key_input}",
                        headers={"X-Admin-Key": admin_key},
                        timeout=5,
                    )
                    if r.status_code == 200:
                        st.success("Key revoked successfully.")
                    elif r.status_code == 404:
                        st.warning("Key not found.")
                    elif r.status_code == 403:
                        st.error("❌ Invalid admin key.")
                    else:
                        st.error(f"Error: {r.text}")
                except Exception as e:
                    st.error(f"Connection error: {e}")

    # ── Verify Key ─────────────────────────────────────────
    st.divider()
    with st.expander("🔍 Verify API Key"):
        verify_key_input = st.text_input("API Key to Verify", placeholder="sk_live_...")
        if st.button("Verify Key"):
            if verify_key_input:
                try:
                    r = httpx.get(
                        f"{base_url}/api/keys/verify",
                        headers={"X-Api-Key": verify_key_input},
                        timeout=5,
                    )
                    data = r.json()
                    if data["valid"]:
                        st.success(f"✅ Valid — Tier: {data['tier']}")
                    else:
                        st.error(f"❌ Invalid or revoked")
                except Exception as e:
                    st.error(f"Connection error: {e}")


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# TAB 3: Metrics Dashboard
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
with tab_metrics:
    st.subheader("Prometheus Metrics Dashboard")

    auto_refresh = st.checkbox("Auto-refresh (every 5s)", value=False)

    if st.button("🔄 Refresh Metrics", use_container_width=True) or auto_refresh:
        try:
            r = httpx.get(f"{base_url}/metrics", timeout=5)
            raw_metrics = r.text

            # Parse Prometheus text format into usable values
            metrics_data = {}
            for line in raw_metrics.strip().split("\n"):
                if line.startswith("#") or not line.strip():
                    continue
                parts = line.split(" ")
                if len(parts) == 2:
                    metrics_data[parts[0]] = float(parts[1])

            # ── Key Counters ───────────────────────────────
            allowed = metrics_data.get('rate_limit_requests_total{status="allowed"}', 0)
            rejected = metrics_data.get('rate_limit_requests_total{status="rejected"}', 0)
            errors = metrics_data.get('rate_limit_requests_total{status="error"}', 0)
            total = allowed + rejected + errors

            st.markdown("### Request Counters")
            mc1, mc2, mc3, mc4 = st.columns(4)
            mc1.metric("📊 Total Requests", f"{int(total)}")
            mc2.metric("✅ Allowed", f"{int(allowed)}")
            mc3.metric("🚫 Rejected", f"{int(rejected)}")
            mc4.metric("❌ Errors", f"{int(errors)}")

            # ── Rejection Rate ─────────────────────────────
            if total > 0:
                rejection_rate = (rejected / total) * 100
                st.metric("📉 Rejection Rate", f"{rejection_rate:.1f}%")
                st.progress(min(rejection_rate / 100, 1.0))

            # ── Latency Histogram ──────────────────────────
            st.markdown("### Rate Check Latency")
            latency_sum = metrics_data.get("rate_limit_check_duration_seconds_sum", 0)
            latency_count = metrics_data.get("rate_limit_check_duration_seconds_count", 0)

            if latency_count > 0:
                avg_latency_ms = (latency_sum / latency_count) * 1000
                lc1, lc2 = st.columns(2)
                lc1.metric("⏱️ Avg Latency", f"{avg_latency_ms:.2f} ms")
                lc2.metric("🔢 Total Checks", f"{int(latency_count)}")

                # Show latency bucket distribution
                buckets = []
                for key, val in sorted(metrics_data.items()):
                    if key.startswith("rate_limit_check_duration_seconds_bucket{le="):
                        le = key.split('"')[1]
                        if le == "+Inf":
                            label = "∞"
                        else:
                            label = f"≤{float(le)*1000:.1f}ms"
                        buckets.append({"Bucket": label, "Count": int(val)})

                if buckets:
                    st.bar_chart(
                        data={b["Bucket"]: b["Count"] for b in buckets},
                        use_container_width=True,
                    )
            else:
                st.info("No latency data yet. Send some requests first.")

            # ── Raw Metrics ────────────────────────────────
            with st.expander("📄 Raw Prometheus Metrics"):
                st.code(raw_metrics, language=None)

        except Exception as e:
            st.error(f"Cannot fetch metrics: {e}")
            st.info("Make sure the rate limiter service is running.")

        if auto_refresh:
            time.sleep(5)
            st.rerun()

# ── Footer ─────────────────────────────────────────────────
st.divider()
st.caption(f"Rate Limiter Testing Dashboard • Connected to: {base_url} • {datetime.now().strftime('%H:%M:%S')}")
