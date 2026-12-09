FROM python:3.11-slim
RUN apt-get update && apt-get install -y --no-install-recommends g++ yosys && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY api/requirements.txt api/requirements.txt
RUN pip install --no-cache-dir -r api/requirements.txt
COPY . .
RUN sh native/build.sh && useradd -m evo && mkdir -p logs && chown evo logs
USER evo
EXPOSE 8000
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8000"]
