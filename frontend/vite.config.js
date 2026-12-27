import { defineConfig, loadEnv } from 'vite';
import vue from '@vitejs/plugin-vue';
export default defineConfig(function (_a) {
    var mode = _a.mode;
    var env = loadEnv(mode, '.', '');
    return {
        plugins: [vue()],
        build: {
            rollupOptions: {
                output: {
                    manualChunks: function (id) {
                        if (id.indexOf('node_modules') === -1)
                            return undefined;
                        if (id.indexOf('echarts') !== -1)
                            return 'vendor-echarts';
                        if (id.indexOf('element-plus') !== -1)
                            return 'vendor-element-plus';
                        if (id.indexOf('@element-plus') !== -1)
                            return 'vendor-element-icons';
                        if (id.indexOf('/vue/') !== -1 || id.indexOf('/vue-router/') !== -1 || id.indexOf('/pinia/') !== -1)
                            return 'vendor-vue';
                        return 'vendor-common';
                    },
                },
            },
        },
        server: {
            port: 5173,
            proxy: {
                '/api': env.VITE_API_PROXY || 'http://127.0.0.1:8010',
            },
        },
    };
});
