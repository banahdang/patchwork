// The only way for HTML text into the page. Everything a server sends is made harmless where it comes in (plain); everything that is drawn goes through paint, which knows
// the few elements and attributes of this page's own templates and drops the rest: no links, frames, forms to elsewhere, pictures, scripts, styles or refreshes, whatever a server,
// an old record or a backup may contain. At the fixed address the browser itself refuses any other way (Trusted Types in _headers, where the browser knows them).
(() => {
  'use strict';
  const LOOK = { '<': '‹', '>': '›', '&': '＆', '"': '″', "'": '’', '`': '‘' }, flat = (s) => s.replace(/[<>&"'`]/g, (c) => LOOK[c]).replace(/[\u0000-\u0008\u000b-\u001f\u007f\u202a-\u202e\u2066-\u2069]/g, ' ');
  // words of a server -> the same words without any sign that means something in HTML. Names of fields too; what could change an object's nature is left out
  function plain(v, deep = 0) {
    if (typeof v === 'string') return flat(v); if (!v || typeof v !== 'object') return v; if (deep > 24) return null; if (Array.isArray(v)) return v.map((x) => plain(x, deep + 1));
    const o = {}; for (const [k, x] of Object.entries(v)) if (!['__proto__', 'constructor', 'prototype'].includes(k)) o[flat(k)] = plain(x, deep + 1); return o;
  }
  const TAGS = new Set('article b br button canvas circle dd details div dl dt em fieldset form g h1 h2 h3 i input label legend li ol option p path rect select small span strong summary svg table tbody td text th tr ul'.split(' '));
  const ATTR = /^(class|id|type|value|name|for|role|checked|selected|disabled|hidden|open|placeholder|inputmode|maxlength|min|max|step|autocomplete|autocapitalize|autocorrect|spellcheck|aria-[a-z]+|data-[a-z0-9-]+|viewbox|width|height|x|y|cx|cy|r|d|fill|stroke|stroke-[a-z]+|text-anchor|transform|points)$/i;
  const STYLE = /^(\s*(width:\s*[\d.]+%|margin(-top|-bottom)?:\s*[\d\spx.]+)\s*;?\s*)*$/;
  const policy = window.trustedTypes ? window.trustedTypes.createPolicy('live-paint', { createHTML: (s) => s }) : { createHTML: (s) => s };
  function paint(el, html) {
    const svg = el.namespaceURI === 'http://www.w3.org/2000/svg', t = document.createElement('template'); t.innerHTML = policy.createHTML(svg ? `<svg>${html}</svg>` : String(html)); // a template is not alive: nothing in it loads or runs
    for (const e of [...t.content.querySelectorAll('*')]) {
      if (!TAGS.has(e.localName)) { e.remove(); continue; }
      for (const a of [...e.attributes]) if (a.name === 'style' ? !STYLE.test(a.value) : !ATTR.test(a.name)) e.removeAttribute(a.name);
    }
    el.replaceChildren(...(svg ? [...t.content.firstChild.childNodes] : [t.content]));
  }
  window.LivePaint = { paint, plain };
})();
