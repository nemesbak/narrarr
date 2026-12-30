# Reconocedor de voz (tinyasr, Apache 2.0) para poner capítulos: binario estático + modelo de español, ~45 MB
FROM rust:1-slim AS oido
ARG TINYASR=c2e03f26442ab2e4b9e14c3919a85eede2f86d84
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates
WORKDIR /w
RUN set -e; U=https://raw.githubusercontent.com/dkaraush/tinyasr/$TINYASR; mkdir -p src/lid include m; \
    for f in Cargo.toml include/tinyasr.h src/compat.rs src/context.rs src/fbank.rs src/ffi.rs src/file.rs src/kernels.rs \
        src/lib.rs src/model.rs src/no_std_runtime.rs src/onnx.rs src/par.rs src/pool.rs src/session.rs src/text.rs \
        src/tinypar.rs src/vad.rs src/zapformer.rs src/lid/ffi.rs src/lid/gemm.rs src/lid/mod.rs; do curl -sfL "$U/$f" -o "$f"; done; \
    for f in silero_vad.onnx en-es-it-pt.tzf; do curl -sfL "$U/models/$f.gz" -o m.gz; gunzip -c m.gz > "m/$f"; done; \
    curl -sfL "$U/LICENSE" -o m/LICENSE
COPY oido.c .
RUN cargo build -q --release --offline --features c-api && \
    gcc -O2 -static -Iinclude oido.c target/release/libtinyasr.a -lm -lpthread -ldl -o m/oido && \
    head -c 128000 /dev/zero | m/oido texto es

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PUID=99 PGID=100 TZ=Europe/Madrid NARRARR_PUERTO=8787 \
    NARRARR_CONFIG=/config NARRARR_BIBLIOTECA=/audiolibros NARRARR_DESCARGAS=/descargas

RUN apt-get update && apt-get install -y --no-install-recommends gosu tzdata ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir $(grep -v '^pytest' requirements.txt)
COPY --from=oido /w/m /opt/oido
COPY app ./app
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && rm -rf /app/app/tests

VOLUME ["/config", "/audiolibros", "/descargas"]
EXPOSE 8787
HEALTHCHECK --interval=60s --timeout=10s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('NARRARR_PUERTO','8787')+'/api/estado',timeout=8)" || exit 1

ENTRYPOINT ["/entrypoint.sh"]
