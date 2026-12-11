export {};

declare global {
  interface Window {
    meloDesktop?: {
      saveFile(request: {
        suggestedName: string;
        mime: string;
        bytes: Uint8Array;
      }): Promise<{ canceled: boolean; filePath?: string }>;
    };
  }
}
