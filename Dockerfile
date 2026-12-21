FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md LICENSE chavanni-marketplace.json ./
COPY src ./src
COPY extensions ./extensions
RUN pip install --no-cache-dir .

CMD ["chavanni-extensions", "list"]
