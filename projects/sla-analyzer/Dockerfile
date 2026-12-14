FROM python:3.12-slim

WORKDIR /app

# Non-root user for production Kubernetes security
RUN useradd --create-home appuser

COPY pyproject.toml README.md ./
COPY src ./src
COPY ui ./ui
COPY sample_data ./sample_data

RUN mkdir -p /app/lakehouse && chown -R appuser:appuser /app

ENV PYTHONPATH=/app/src
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV SLA_HOST=0.0.0.0
ENV SLA_PORT=8000
ENV SLA_LAKEHOUSE_DIR=/app/lakehouse

EXPOSE 8000
USER appuser

ENTRYPOINT ["python", "-m", "sla_analyzer.server"]
CMD ["--auto-seed"]
