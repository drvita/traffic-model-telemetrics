FROM node:22-alpine

WORKDIR /app

COPY . .

EXPOSE 3000

# run.mjs valida variables de entorno y arranca Next.js (o servidor placeholder mientras se diseña en Stitch MCP)
CMD ["node", "run.mjs"]
