FROM node:22-bookworm-slim
RUN npm install -g @openai/codex@0.178.0 --no-audit --no-fund
COPY check.sh /check.sh
USER node
CMD ["sh", "/check.sh"]
