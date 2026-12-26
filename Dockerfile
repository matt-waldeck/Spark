# Search server, copied into the app image below. Dependabot watches this line: a PR that
# changes it is the "new Typesense version" notice (see "Updating Typesense" in the README).
FROM typesense/typesense:27.1 AS typesense

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=typesense /opt/typesense-server /usr/local/bin/typesense-server
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8080
# Starts Typesense, waits for it, runs migrations, then starts the web server
CMD ["python", "-m", "app.launch"]
