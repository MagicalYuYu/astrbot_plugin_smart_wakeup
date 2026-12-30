/* Schema model shared by loading, resetting, template creation and readback. */
(function (root) {
    'use strict';
    const clone = v => v === undefined ? undefined : JSON.parse(JSON.stringify(v));
    const record = v => v && typeof v === 'object' && !Array.isArray(v);
    function defaults(s) {
        if (s.type === 'object') {
            const result = record(s.default) ? clone(s.default) : {};
            for (const [k, v] of Object.entries(s.items || {}))
                if (!(k in result)) result[k] = defaults(v);
            return result;
        }
        if (s.type === 'list' || s.type === 'template_list') return clone(s.default || []);
        if ('default' in s) return clone(s.default);
        return ({bool:false, int:0, float:0, string:'', text:''})[s.type] ?? null;
    }
    function normalize(s, value) {
        if (value === undefined) return defaults(s);
        if (s.type === 'object') {
            if (value === null) return defaults(s);
            if (!record(value)) throw new Error('配置对象格式异常，请检查原生配置');
            const result = clone(value);
            for (const [k, field] of Object.entries(s.items || {})) result[k] = normalize(field, result[k]);
            return result;
        }
        if (s.type === 'list' || s.type === 'template_list') {
            if (value === null) return defaults(s);
            if (!Array.isArray(value)) throw new Error('配置列表格式异常，请检查原生配置');
            if (s.type === 'list') return clone(value);
            return value.map(entry => {
                if (!record(entry)) throw new Error('模板记录格式异常，请检查原生配置');
                const keys = Object.keys(s.templates || {});
                const key = entry.__template_key || (keys.length === 1 ? keys[0] : null);
                const template = s.templates?.[key];
                if (!template) return clone(entry);
                const row = normalize({type:'object', items:template.items}, entry);
                row.__template_key = key;
                return row;
            });
        }
        if (value === '' && s.default === null && ['int', 'float'].includes(s.type)) return null;
        return value === null && s.default !== null ? defaults(s) : clone(value);
    }
    function normalizeConfig(schema, input) {
        if (!record(input)) throw new Error('配置响应格式异常');
        const result = {};
        for (const [key, val] of Object.entries(input))
            if (key !== 'version' && !key.startsWith('_')) result[key] = clone(val);
        for (const [key, s] of Object.entries(schema))
            if (record(s) && s.items) result[key] = normalize(s, result[key]);
        return result;
    }
    function clean(value) {
        if (Array.isArray(value)) return value.map(clean);
        if (record(value)) return Object.fromEntries(Object.entries(value).filter(([k]) => k !== '_uid').map(([k,v]) => [k,clean(v)]));
        return value;
    }
    function equal(a,b) {
        if (Array.isArray(a) || Array.isArray(b)) return Array.isArray(a) && Array.isArray(b) && a.length === b.length && a.every((v,i) => equal(v,b[i]));
        if (record(a) || record(b)) return record(a) && record(b) && Object.keys(a).length === Object.keys(b).length && Object.keys(a).every(k => Object.hasOwn(b,k) && equal(a[k],b[k]));
        return a === b;
    }
    function makeTemplate(s, key) {
        const result = defaults({type:'object', items:s.templates[key].items});
        result.__template_key = key;
        return result;
    }
    const api={defaults,normalize,normalizeConfig,clean,equal,makeTemplate};
    if (typeof module !== 'undefined') module.exports=api;
    if (root) root.SmartWakeupSchema=api;
})(typeof window !== 'undefined' ? window : null);
