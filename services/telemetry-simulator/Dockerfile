# PYTHON_IMAGE can point at an internal mirror.
ARG PYTHON_IMAGE=python:3.13-slim

FROM ${PYTHON_IMAGE} AS build
WORKDIR /build
COPY pyproject.toml ./
COPY src ./src
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install --no-cache-dir .

FROM ${PYTHON_IMAGE}
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 GII_SIM_HOST=0.0.0.0
COPY --from=build /opt/venv /opt/venv
USER 10001:10001
EXPOSE 9500
HEALTHCHECK --interval=10s --timeout=3s --start-period=10s --retries=3 \
  CMD ["python3", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:9500/healthz', timeout=2)"]
ENTRYPOINT ["python3", "-m", "gii_simulator"]
