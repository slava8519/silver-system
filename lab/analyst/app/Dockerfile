ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}
ARG COMMIT_SHA
LABEL org.opencontainers.image.revision=${COMMIT_SHA}
WORKDIR /app
COPY service.py telemetry.py orders.py ./
RUN python -c "import re,sys,pathlib; sha=sys.argv[1]; re.fullmatch('[a-f0-9]{40}',sha) or sys.exit(1); pathlib.Path('REVISION').write_text(sha)" "$COMMIT_SHA" \
    && mkdir -p /logs && chown 10001:10001 /logs
USER 10001:10001
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
EXPOSE 8080
ENTRYPOINT ["python", "service.py"]
CMD ["orders"]
