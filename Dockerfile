FROM python:3.11-slim

# Install system deps for pyzk (needs network sockets only — no extra libs needed)
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app.py attendance_system.py ./
COPY templates/ templates/

# Create the data directory for the SQLite cache
RUN mkdir -p /app/data

EXPOSE 5050

CMD ["python", "app.py"]
