FROM python:3.12-slim
WORKDIR /app
COPY index.html messages.js messages.css parrot.glb message_server.py ./
COPY vendor ./vendor
ENV PORT=8000 HOST=0.0.0.0
EXPOSE 8000
CMD ["python", "message_server.py"]
