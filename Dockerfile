# Everything the project needs in one container: PostgreSQL 16 + pgvector, Python, Tesseract, the search model.
FROM pgvector/pgvector:0.8.1-pg16-trixie

RUN apt-get update \
 && apt-get install -y --no-install-recommends python3 python3-venv tesseract-ocr curl \
 && rm -rf /var/lib/apt/lists/*

ENV PATH=/opt/venv/bin:$PATH HF_HOME=/opt/hf TZ=Asia/Kolkata PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1

# CPU-only PyTorch: the default Intel build downloads several GB of graphics-card files we never use
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/venv \
 && pip install --no-cache-dir torch==2.15.0 --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir -r /tmp/requirements.txt
RUN python -c "from sentence_transformers import SentenceTransformer as S; S('sentence-transformers/all-MiniLM-L6-v2')" \
 && chmod -R a+rX /opt/hf

WORKDIR /app
RUN chown postgres:postgres /app
COPY --chown=postgres:postgres . .
# PostgreSQL refuses to run as root
USER postgres
EXPOSE 5050
ENTRYPOINT []
CMD ["bash", "docker-start.sh"]
