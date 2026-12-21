FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md LICENSE chavanni-marketplace.json ./
COPY src ./src
COPY extensions ./extensions

RUN pip install --no-cache-dir . \
    && useradd --uid 1000 --create-home --shell /usr/sbin/nologin runner \
    && mkdir -p /data \
    && chown runner:runner /data

USER runner
ENV CHAVANNI_RUNNER_HOME=/data \
    CHAVANNI_RUNNER_PORT=4310 \
    PATH="/usr/local/bin:${PATH}"

VOLUME /data
EXPOSE 4310

CMD ["chavanni-runner", "serve"]
