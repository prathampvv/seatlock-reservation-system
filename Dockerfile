FROM python:3.12-slim
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt "psycopg[binary,pool]>=3.2,<4" "celery[redis]>=5.4,<6"
COPY app.py demo.py index.html worker.py ./
RUN python demo.py
CMD ["python","-m","uvicorn","app:app","--host","0.0.0.0"]
