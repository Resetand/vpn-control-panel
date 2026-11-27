import { defineConfig } from 'vite';

export default defineConfig(({ command }) => ({
  base: command === 'serve' ? '/admin/' : './',
  build: {
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [{ name: 'mantine', test: /node_modules[\\/]@mantine[\\/]/ }],
        },
      },
      onLog(level, log, handler) {
        // Mantine and React Router also support server components. This bundle is client-only.
        if (log.code === 'MODULE_LEVEL_DIRECTIVE' && log.message.includes('"use client"')) return;
        handler(level, log);
      },
    },
  },
}));
