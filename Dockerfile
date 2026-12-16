# Author: Salman Malik
FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY portops ./portops
RUN pip install --no-cache-dir . && useradd --create-home app

USER app
EXPOSE 8000
CMD ["uvicorn", "portops.api:app", "--host", "0.0.0.0", "--port", "8000"]
