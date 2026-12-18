FROM python:3.12-alpine

RUN pip install --no-cache-dir pyftpdlib==2.2.0 argon2-cffi pyOpenSSL

WORKDIR /app
COPY ftp/server.py /app/server.py
COPY shared /app/shared
RUN python -m py_compile /app/server.py

EXPOSE 21 40000-40100

CMD ["python", "/app/server.py"]
