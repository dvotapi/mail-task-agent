FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY prompts ./prompts
COPY config ./config
COPY eval ./eval

# права на чтение кода не зависят от прав файлов на машине, где собирают образ
RUN chmod -R a+rX /app

# агент работает от непривилегированного пользователя и пишет только в /app/data и /app/logs
RUN useradd --create-home --uid 1000 agent && mkdir -p data logs traces && chown -R agent data logs traces
USER agent

ARG GIT_COMMIT=dev
ENV GIT_COMMIT=${GIT_COMMIT}
EXPOSE 8000
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health')"
CMD ["uvicorn", "app.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
