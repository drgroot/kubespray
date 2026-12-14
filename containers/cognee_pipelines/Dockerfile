FROM python:3.13-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-impress libreoffice-writer poppler-utils tesseract-ocr tesseract-ocr-eng \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY api.py extract.py filebrowse.py improve.py session_memory.py email_sync.py ./

USER 1000:1000
ENTRYPOINT ["python", "-u"]
CMD ["/app/filebrowse.py"]
