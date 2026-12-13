FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

COPY streamlit_dossier_app/requirements.docker.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY streamlit_dossier_app/ /app/streamlit_dossier_app/
COPY backend/ /app/backend/

EXPOSE 8501

CMD ["python", "-m", "streamlit", "run", "streamlit_dossier_app/app.py", "--server.port", "8501", "--server.headless", "true"]
