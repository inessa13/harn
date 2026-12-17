FROM python:3.12-slim-trixie

WORKDIR /app
ENV PYTHONUNBUFFERED=1

RUN sed -i "s|http://deb.debian.org|https://deb.debian.org|g" /etc/apt/sources.list.d/debian.sources \
    && apt-get update \
    && apt-get install -y --no-install-recommends git openssh-client \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN python -m pip install --no-cache-dir -r requirements.txt

COPY harn/ harn/
CMD ["python", "-m", "harn"]
