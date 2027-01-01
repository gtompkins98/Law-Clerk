# One dependency has to be compiled, so the full image builds and the slim one runs.
FROM python:3.13 AS build
RUN pip install --no-cache-dir uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
# Compiling Python ahead of time makes the first visit after a quiet spell faster.
RUN uv sync --frozen --no-dev --no-cache --compile-bytecode

FROM python:3.13-slim
WORKDIR /app
COPY --from=build /app/.venv .venv
COPY lawclerk lawclerk
RUN useradd --no-create-home app
USER app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1
CMD ["sh", "-c", "exec uvicorn --factory lawclerk.app:create_app --host 0.0.0.0 --port ${PORT:-8080} --proxy-headers --forwarded-allow-ips='*'"]
