FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TMPDIR=/tmp \
    UV_PYTHON_DOWNLOADS=never \
    VERILOG_WORKSPACE=/workspace

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates \
        iverilog \
        python3 \
        yosys \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv

WORKDIR /app

COPY pyproject.toml uv.lock README.md ./
COPY src ./src

RUN uv sync --frozen --no-dev --python /usr/bin/python3 \
    && chmod -R a+rX /app

RUN useradd --create-home --home-dir /nonexistent --shell /usr/sbin/nologin --uid 10001 verilog \
    && mkdir -p /workspace

USER 10001:10001

ENTRYPOINT ["/app/.venv/bin/verilog-mcp"]
