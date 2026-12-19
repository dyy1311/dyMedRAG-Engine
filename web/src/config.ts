export type ConsoleConfig = {
  pythonApiBase: string;
};

/** 读取网页工程配置。缺键或非法值直接失败，不在代码里补地址。 */
export function loadConsoleConfig(raw: unknown): ConsoleConfig {
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
    throw new Error("console.config.json 缺少 pythonApiBase");
  }
  if (!Object.prototype.hasOwnProperty.call(raw, "pythonApiBase")) {
    throw new Error("console.config.json 缺少 pythonApiBase");
  }
  const value = (raw as { pythonApiBase: unknown }).pythonApiBase;
  if (typeof value !== "string" || value.trim() === "") {
    throw new Error("console.config.json 的 pythonApiBase 必须是地址");
  }
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new Error("console.config.json 的 pythonApiBase 必须是地址");
  }
  if (url.protocol !== "http:" && url.protocol !== "https:") {
    throw new Error("console.config.json 的 pythonApiBase 必须是地址");
  }
  return { pythonApiBase: value };
}
