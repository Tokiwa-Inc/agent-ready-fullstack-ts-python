/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_API_BASE_URL?: string;
  readonly VITE_ENABLE_MSW?: string;
  readonly VITE_MOCK_MOVES?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
