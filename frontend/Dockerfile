FROM node:22-alpine
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --omit=dev
COPY index.html app.js style.css server.js icon.svg manifest.webmanifest sw.js ./
ENV HOST=0.0.0.0
CMD ["node", "server.js"]
