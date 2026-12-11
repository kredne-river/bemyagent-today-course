FROM python:3.12-slim
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 MCP_HOST=0.0.0.0 MCP_PORT=8000
COPY pyproject.toml ./
COPY mcp-server/mcp_server ./mcp-server/mcp_server
RUN pip install --no-cache-dir . && useradd --uid 10001 --create-home outing
USER outing
EXPOSE 8000
CMD ["today-outing-mcp"]
