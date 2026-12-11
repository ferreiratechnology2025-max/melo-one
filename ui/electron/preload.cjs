const { contextBridge, ipcRenderer } = require("electron");

contextBridge.exposeInMainWorld("meloDesktop", {
  saveFile: (request) => ipcRenderer.invoke("melo:save-file", request),
});
