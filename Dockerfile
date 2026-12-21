FROM python:3.12-slim
# Some servers reach the internet through a proxy that re-signs https traffic with its own certificate.
# The deploy copies the server's trusted certificates into ca/, so the image trusts the same ones.
COPY ca/ /tmp/ca/
RUN if [ -s /tmp/ca/host-ca-bundle.crt ]; then cp /tmp/ca/host-ca-bundle.crt /etc/ssl/certs/ca-certificates.crt; fi; rm -rf /tmp/ca
ENV SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    REQUESTS_CA_BUNDLE=/etc/ssl/certs/ca-certificates.crt \
    PIP_CERT=/etc/ssl/certs/ca-certificates.crt
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY bot.py feed.py store.py auth.py rbac.py admin.py ./
COPY static ./static
RUN useradd -u 10001 -m bot
USER 10001
ENV HOST=0.0.0.0 PORT=5000
EXPOSE 5000
CMD ["python", "-u", "bot.py"]