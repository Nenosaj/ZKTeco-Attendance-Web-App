FROM python:3.11-alpine3.25@sha256:66efe2080936ef8bc36355278e0df15159d1287a020af34176d0079e9b8d4586

# Install system deps for pyzk (needs network sockets only — no extra libs needed)
WORKDIR /app

COPY requirements.txt .
RUN apk upgrade --no-cache \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check \
    && python -m pip uninstall -y wheel setuptools pip \
    && rm -rf /usr/local/lib/python3.11/ensurepip

COPY app.py attendance_system.py ./
COPY templates/ templates/

# Create the data directory for the SQLite cache
RUN mkdir -p /app/data

EXPOSE 5050

CMD ["python", "app.py"]
