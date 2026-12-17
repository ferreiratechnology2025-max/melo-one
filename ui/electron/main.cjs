const { app, BrowserWindow, Menu, dialog, ipcMain, session } = require("electron");
const { spawn } = require("node:child_process");
const fs = require("node:fs/promises");
const path = require("node:path");
const readline = require("node:readline");

const projectRoot = path.resolve(__dirname, "..", "..");
app.setName("MELO ONE");
app.setAppUserModelId("FerreiraTechnology.MeloOne");
let backend = null;
let quitting = false;

function safeSuggestedName(value) {
  const candidate = path.basename(String(value || "artefato"));
  return candidate.replace(/[<>:"/\\|?*\x00-\x1F]/g, "_").trim() || "artefato";
}

ipcMain.handle("melo:save-file", async (event, request) => {
  if (!request || typeof request !== "object") throw new Error("pedido de exportação inválido");
  const bytes = request.bytes;
  if (!(bytes instanceof Uint8Array) && !(bytes instanceof ArrayBuffer) && !Array.isArray(bytes)) {
    throw new Error("conteúdo de exportação inválido");
  }
  const data = Buffer.from(bytes instanceof ArrayBuffer ? new Uint8Array(bytes) : bytes);
  if (data.byteLength > 256 * 1024 * 1024) throw new Error("artefato excede o limite de exportação");
  const mime = typeof request.mime === "string" ? request.mime : "application/octet-stream";
  const win = BrowserWindow.fromWebContents(event.sender);
  const result = await dialog.showSaveDialog(win, {
    defaultPath: safeSuggestedName(request.suggestedName),
    filters: [{ name: mime, extensions: [safeSuggestedName(request.suggestedName).split(".").pop() || "bin"] }],
  });
  if (result.canceled || !result.filePath) return { canceled: true };
  await fs.writeFile(result.filePath, data);
  return { canceled: false, filePath: result.filePath };
});

function isLocalAppOrigin(value) {
  try {
    const url = new URL(value || "");
    return url.protocol === "http:" && url.hostname === "127.0.0.1";
  } catch {
    return false;
  }
}

function configurePermissions() {
  const appSession = session.defaultSession;
  appSession.setPermissionCheckHandler((webContents, permission, origin, details) => (
    permission === "media" && details.mediaType === "audio" && isLocalAppOrigin(origin || webContents?.getURL())
  ));
  appSession.setPermissionRequestHandler((webContents, permission, callback, details) => (
    callback(
      permission === "media" &&
      details.mediaTypes?.includes("audio") &&
      !details.mediaTypes.includes("video") &&
      isLocalAppOrigin(details.securityOrigin || webContents.getURL()),
    )
  ));
}

function startBackend() {
  const packaged = app.isPackaged;
  const dataRoot = app.getPath("userData");
  const backendExecutable = path.join(process.resourcesPath, "backend", "melo-one-backend.exe");
  const python = process.env.MELO_PYTHON || "py";
  const pythonArgs = process.env.MELO_PYTHON ? [] : ["-3.11"];
  const developmentDataDir = process.env.MELO_USER_DATA_DIR ? path.resolve(process.env.MELO_USER_DATA_DIR) : null;
  const args = packaged
    ? ["--host", "127.0.0.1", "--port", "0", "--no-open", "--data-dir", dataRoot, "--static-root", path.join(process.resourcesPath, "ui-dist")]
    : [...pythonArgs, "-m", "control_os.web_api", "--host", "127.0.0.1", "--port", "0", "--no-open", "--static-root", path.join(projectRoot, "ui", "dist"), ...(developmentDataDir ? ["--data-dir", developmentDataDir] : [])];
  const environment = { ...process.env, PYTHONUNBUFFERED: "1" };
  if (packaged) {
    delete environment.MELO_AUTHORIZED_PROJECTS;
    delete environment.MELO_KNOWLEDGE_ROOT;
    delete environment.MELO_PYTHON;
    environment.MELO_KNOWLEDGE_ROOT = path.join(dataRoot, "data", "learned_knowledge");
  }
  backend = spawn(
    packaged ? backendExecutable : python,
    args,
    {
      cwd: packaged ? path.dirname(backendExecutable) : projectRoot,
      env: environment,
      stdio: ["ignore", "pipe", "ignore"],
      windowsHide: true,
    },
  );

  return new Promise((resolve, reject) => {
    const output = readline.createInterface({ input: backend.stdout });
    const timeout = setTimeout(() => reject(new Error("O backend do MELO ONE não iniciou a tempo.")), 15_000);
    const finish = (error, url) => {
      clearTimeout(timeout);
      output.close();
      if (error) reject(error);
      else resolve(url);
    };
    output.on("line", (line) => {
      const match = line.match(/http:\/\/127\.0\.0\.1:(\d+)\//);
      if (match) finish(null, `http://127.0.0.1:${match[1]}/`);
    });
    backend.once("error", (error) => finish(error));
    backend.once("exit", (code) => {
      if (!quitting) finish(new Error(`O backend encerrou antes de iniciar (${code ?? "sem código"}).`));
    });
  });
}

function stopBackend() {
  if (!backend || backend.killed) return;
  const pid = backend.pid;
  backend.kill();
  if (process.platform === "win32" && pid) {
    spawn("taskkill", ["/pid", String(pid), "/t", "/f"], { windowsHide: true, stdio: "ignore" });
  }
  backend = null;
}

async function createWindow() {
  const url = await startBackend();
  const window = new BrowserWindow({
    title: "MELO ONE",
    width: 1440,
    height: 920,
    minWidth: 960,
    minHeight: 640,
    backgroundColor: "#101114",
    icon: app.isPackaged
      ? path.join(process.resourcesPath, "ui-public", "melo-one.ico")
      : path.join(projectRoot, "ui", "public", "melo-one.ico"),
    show: false,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      preload: path.join(__dirname, "preload.cjs"),
      sandbox: true,
    },
  });
  window.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  await window.loadURL(url);
  window.once("ready-to-show", () => window.show());
}

app.whenReady().then(() => {
  if (process.env.MELO_USER_DATA_DIR) app.setPath("userData", path.resolve(process.env.MELO_USER_DATA_DIR));
  Menu.setApplicationMenu(null);
  configurePermissions();
  return createWindow();
}).catch((error) => {
  dialog.showErrorBox("MELO ONE não iniciou", error instanceof Error ? error.message : String(error));
  app.quit();
});
app.on("before-quit", () => {
  quitting = true;
  stopBackend();
});
app.on("window-all-closed", () => app.quit());
app.on("activate", () => {
  if (BrowserWindow.getAllWindows().length === 0) createWindow().catch(() => app.quit());
});
