ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE} AS dependencies
WORKDIR /app
COPY --chmod=644 requirements.txt ./
RUN python -m pip install --disable-pip-version-check --no-cache-dir --require-hashes --only-binary=:all: -r requirements.txt

FROM dependencies
ARG COMMIT_SHA
LABEL org.opencontainers.image.revision=$COMMIT_SHA
ENV SERVICE_SHA=$COMMIT_SHA PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --chmod=644 *.py ./
USER 10001:10001
ENTRYPOINT ["python", "service.py"]
