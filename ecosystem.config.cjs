const path = require("path");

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
      script: path.join(process.env.LOCALAPPDATA || "", "ngrok", "ngrok.exe"),
      args: "http 8000 --log=stdout",
      interpreter: "none",
      autorestart: true,
      watch: false,
    },
  ],
};
