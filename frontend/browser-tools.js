// 此模块在 Vuex 读取 MEMBER 之前执行。保留已有页面和模板使用的全局接口。
window.SessionStorage = {
  get(key) {
    const value = sessionStorage.getItem(key);
    if (value && value !== 'undefined') return JSON.parse(value);
  },
  set(key, value) {
    sessionStorage.setItem(key, JSON.stringify(value));
  },
  remove(key) {
    sessionStorage.removeItem(key);
  },
  clearAll() {
    sessionStorage.clear();
  }
};

const alphabet = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz';
const tools = {
  isEmpty(value) {
    return typeof value === 'string' ? !value.trim()
      : !value || JSON.stringify(value) === '{}' || value.length === 0;
  },
  isNotEmpty(value) {
    return !tools.isEmpty(value);
  },
  copy(value) {
    if (tools.isNotEmpty(value)) return JSON.parse(JSON.stringify(value));
  },
  array2Tree(rows, parentId) {
    if (tools.isEmpty(rows)) return [];
    // 按数值父键分组一次，仍按输入顺序挂回原对象，字符串和数字 ID 可以混用。
    const groups = new Map();
    for (const item of rows) {
      const parent = Number(item.parent);
      if (Number.isNaN(parent)) continue;
      if (!groups.has(parent)) groups.set(parent, []);
      groups.get(parent).push(item);
    }
    function children(id) {
      const result = groups.get(Number(id)) || [];
      for (const item of result) {
        const nested = children(item.id);
        if (nested.length) item.children = nested;
      }
      return result;
    }
    return children(parentId);
  },
  uuid(len, radix = 62) {
    const chars = [];
    for (let i = 0; i < len; i++) chars.push(alphabet[0 | Math.random() * (radix || alphabet.length)]);
    return chars.join('');
  }
};
window.Tool = tools;
