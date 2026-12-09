# EvoHDL cloud service image (NOT built or run in the development sandbox -- no docker there; the steps below are the standard ones).
#   docker build -f cloud/Dockerfile -t evohdl-cloud .
#   docker run -p 8080:8080 -e EVOHDL_ADMIN_TOKEN=change-me -e EVOHDL_RECEIPT_KEY=change-me -v evohdl-data:/data evohdl-cloud
FROM python:3.12-slim AS build
RUN apt-get update && apt-get install -y --no-install-recommends g++ make && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY native/ native/
RUN make -C native AVX2=0                       # portable x86-64 kernel (AVX2=auto would tie the image to the build host's CPU)

FROM python:3.12-slim
RUN useradd -m evohdl
WORKDIR /app
COPY cloud/requirements.txt cloud/requirements.txt
RUN pip install --no-cache-dir -r cloud/requirements.txt
COPY evohdl/ evohdl/
COPY verification/ verification/
COPY distributed/ distributed/
COPY cloud/ cloud/
COPY libs/sky130_hd_usable.lib libs/sky130_hd_usable.lib
COPY --from=build /app/native/evohdl_native.so native/evohdl_native.so
RUN mkdir -p /data && chown evohdl /data
USER evohdl
ENV EVOHDL_NATIVE_LIB=/app/native/evohdl_native.so
EXPOSE 8080
VOLUME /data
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/healthz')" || exit 1
CMD ["python", "cloud/api_server.py", "--host", "0.0.0.0", "--port", "8080", "--workdir", "/data"]
