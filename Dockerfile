FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates \
    && rm -rf /var/lib/apt/lists/*

COPY certs/ /tmp/certs/
RUN for f in /tmp/certs/*.cer /tmp/certs/*.crt /tmp/certs/*.pem; do \
      if [ -f "$f" ]; then cp "$f" "/usr/local/share/ca-certificates/$(basename "$f").crt"; fi; \
    done && update-ca-certificates && rm -rf /tmp/certs

ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

EXPOSE 8000

CMD ["python", "main.py"]
