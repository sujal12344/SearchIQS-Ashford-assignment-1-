module.exports = {
  apps: [
    {
      name: "searchiqs-ui",
      script: ".venv\\Scripts\\uvicorn.exe",
      args: "app:app --host 0.0.0.0 --port 8000",
      interpreter: "none",
      autorestart: true,
      watch: false,
    },
    {
      name: "searchiqs-ngrok",
      script: "ngrok",
      args: "http 8000",
      interpreter: "none",
      autorestart: true,
      watch: false,
    },
  ],
};
