FROM nginx:1.27-alpine
COPY web/nginx.conf /etc/nginx/nginx.conf
COPY web/index.html web/preview.html web/styles.css web/app.js web/shader.js /usr/share/nginx/html/
COPY web/favicon.svg /usr/share/nginx/html/favicon.svg
EXPOSE 8080
