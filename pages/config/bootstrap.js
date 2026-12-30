/* Independent startup fallback: works even when Vue or bridge cannot load. */
(() => {
    const box = () => document.getElementById('boot-fallback');
    const fail = () => {
        const el = box();
        if (!el || document.querySelector('#app[data-v-app]')) return;
        el.querySelector('p').textContent = '配置界面未能启动。请刷新插件页面重试，或使用 AstrBot 原生插件配置。';
        el.querySelector('button').hidden = false;
    };
    window.addEventListener('error', fail, true);
    document.addEventListener('DOMContentLoaded', () => {
        box()?.querySelector('button').addEventListener('click', () => location.reload());
        setTimeout(fail, 8000);
    });
})();
