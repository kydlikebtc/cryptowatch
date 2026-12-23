/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** 日志级别：debug / info / warn / error，缺省开发 debug、生产 warn。 */
  readonly VITE_LOG_LEVEL?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
