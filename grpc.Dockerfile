FROM python:3.11-slim

WORKDIR /app

# Install application dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy full application code and compiled protos
COPY . .

# Expose gRPC service (50051) and Prometheus metrics exporter (9092)
EXPOSE 50051
EXPOSE 9092

# Run gRPC microservice server
CMD ["python", "-m", "app.grpc_server.server"]
