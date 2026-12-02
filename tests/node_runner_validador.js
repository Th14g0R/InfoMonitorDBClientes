const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const jsPath = process.argv[2];
const code = fs.readFileSync(jsPath, 'utf8');

// 1. Validação exata das quatro funções originais
const mod = require(jsPath);
const { modulo10, checksum12, gerarChaveCliente, calcularSenhaDiaria } = mod;

assert.strictEqual(typeof modulo10, 'function');
assert.strictEqual(typeof checksum12, 'function');
assert.strictEqual(typeof gerarChaveCliente, 'function');
assert.strictEqual(typeof calcularSenhaDiaria, 'function');

const vetoresModulo10 = [
  ['0000009', 3],
  ['1000009', 0],
  ['1334279', 1],
  ['1234569', 4],
  ['9999999', 5],
  ['5000009', 8],
  ['0012349', 5],
];
for (const [entrada, esperado] of vetoresModulo10) {
  assert.strictEqual(modulo10(entrada), esperado, `modulo10(${entrada})`);
}

const vetoresChecksum12 = [
  ['133427910000', 0],
  ['133427911234', 8],
  ['000000930000', 2],
  ['999999959999', 6],
];
for (const [entrada, esperado] of vetoresChecksum12) {
  assert.strictEqual(checksum12(entrada), esperado, `checksum12(${entrada})`);
}

const vetoresSenhaDiaria = [
  [[2026, 1, 1], 202610010],
  [[2026, 5, 9], 1823850810],
  [[2026, 10, 5], 1013005250],
  [[2026, 10, 10], 20260110],
  [[2026, 10, 15], 1033265865],
  [[2026, 12, 2], 405242040],
  [[2026, 12, 20], 40524240],
  [[2026, 12, 31], 263407703],
];
for (const [[ano, mes, dia], esperado] of vetoresSenhaDiaria) {
  assert.strictEqual(calcularSenhaDiaria(ano, mes, dia), esperado, `calcularSenhaDiaria(${ano},${mes},${dia})`);
}

for (const pre of ['000000', '001234', '100000', '133427', '123456', '999999']) {
  for (let i = 0; i < 30; i++) {
    const chave = gerarChaveCliente(pre);
    assert.match(chave, /^\d{13}$/);
    assert.strictEqual(chave.slice(0, 6), pre);
    assert.strictEqual(chave[6], '9');
    assert.strictEqual(Number(chave[7]), modulo10(pre + '9'));
    assert.strictEqual(Number(chave[12]), checksum12(chave.slice(0, 12)));
  }
}

// 2. Contrato de pill no menu + modal padrão InfoMonitor (geração, foco, fechamento, cópia)
function createEl(tag = 'div') {
  const listeners = {};
  const attrs = {};
  const classes = new Set();
  const el = {
    tagName: tag.toUpperCase(),
    textContent: '',
    value: '',
    dataset: {},
    style: {},
    parentElement: null,
    focusedCount: 0,
    classList: {
      add(c) { classes.add(c); },
      remove(c) { classes.delete(c); },
      contains(c) { return classes.has(c); },
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    focus() { el.focusedCount += 1; docRef.activeElement = el; },
    select() {},
    setSelectionRange() {},
    appendChild(child) { child.parentElement = el; return child; },
    remove() {},
    addEventListener(type, fn) {
      listeners[type] = listeners[type] || [];
      listeners[type].push(fn);
    },
    dispatch(type, extra = {}) {
      const ev = Object.assign({ preventDefault() {}, target: el }, extra);
      for (const fn of listeners[type] || []) fn(ev);
      return ev;
    },
  };
  let docRef = { activeElement: null };
  el._bindDoc = (d) => { docRef = d; };
  return el;
}

function buildHarness({ fakeNow = new Date(2026, 11, 2, 10, 0, 0), hasClipboard = true, execCopyOk = false } = {}) {
  const body = createEl('body');
  const nav = createEl('nav');
  const elements = {
    preChaveInput: createEl('input'),
    validadorModal: createEl('div'),
    validadorModalFechar: createEl('button'),
    chaveValor: createEl('button'),
    validadorPreResumo: createEl('strong'),
    validadorCopiaStatus: createEl('div'),
    validadorSenhaBtn: createEl('button'),
    senhaHojeValor: createEl('span'),
    validadorSenhaStatus: createEl('span'),
  };
  elements.validadorModal.setAttribute('aria-hidden', 'true');
  elements.validadorModal.parentElement = nav;

  const docListeners = {};
  const winListeners = {};
  let currentNow = fakeNow;
  function FakeDate(...args) {
    if (args.length === 0) return new Date(currentNow.getTime());
    return new Date(...args);
  }
  FakeDate.now = () => currentNow.getTime();

  let copiedViaFallback = null;
  let selectionCalled = false;
  const documentMock = {
    readyState: 'complete',
    activeElement: elements.preChaveInput,
    body,
    getElementById: (id) => elements[id] || null,
    createElement: (tag) => {
      const created = createEl(tag);
      created._bindDoc(documentMock);
      if (tag === 'textarea') {
        created._isCopyTemp = true;
        documentMock._lastTextarea = created;
      }
      return created;
    },
    createRange: () => ({ selectNodeContents: () => {} }),
    execCommand: (cmd) => {
      if (cmd === 'copy' && documentMock._lastTextarea) {
        copiedViaFallback = documentMock._lastTextarea.value;
      }
      return execCopyOk;
    },
    addEventListener: (t, fn) => {
      docListeners[t] = docListeners[t] || [];
      docListeners[t].push(fn);
    },
  };
  Object.values(elements).forEach((el) => el._bindDoc(documentMock));

  const sandbox = {
    Date: FakeDate,
    setInterval: () => 1,
    setTimeout: () => 1,
    clearTimeout: () => {},
    window: {
      addEventListener: (t, fn) => {
        winListeners[t] = winListeners[t] || [];
        winListeners[t].push(fn);
      },
      getSelection: () => ({
        removeAllRanges: () => {},
        addRange: () => { selectionCalled = true; },
      }),
    },
    navigator: hasClipboard ? { clipboard: { writeText: () => Promise.resolve() } } : {},
    document: documentMock,
  };
  vm.runInNewContext(code, sandbox);

  return {
    elements,
    documentMock,
    winListeners,
    dispatchDoc: (type, ev = {}) => {
      const event = Object.assign({ preventDefault() {} }, ev);
      for (const fn of docListeners[type] || []) fn(event);
    },
    setNow: (d) => { currentNow = d; },
    getCopiedFallback: () => copiedViaFallback,
    wasSelected: () => selectionCalled,
  };
}

async function runDomTests() {
  const h = buildHarness();
  const { elements, documentMock } = h;

  // Modal movido para body e senha do dia preenchida
  assert.strictEqual(elements.validadorModal.parentElement, documentMock.body);
  assert.strictEqual(elements.senhaHojeValor.textContent, String(calcularSenhaDiaria(2026, 12, 2)));
  assert.strictEqual(elements.validadorModal.classList.contains('active'), false);
  assert.strictEqual(elements.validadorModal.getAttribute('aria-hidden'), 'true');

  // Menos de 6 dígitos com zero inicial: não abre modal
  elements.preChaveInput.value = '00a1b2';
  elements.preChaveInput.dispatch('input');
  assert.strictEqual(elements.preChaveInput.value, '0012');
  assert.strictEqual(elements.validadorModal.classList.contains('active'), false);

  // 6º dígito abre modal automaticamente, gera chave preservando zero inicial e foca chaveValor
  elements.preChaveInput.value = '001234';
  elements.preChaveInput.dispatch('input');
  assert.strictEqual(elements.validadorModal.classList.contains('active'), true);
  assert.strictEqual(elements.validadorModal.getAttribute('aria-hidden'), 'false');
  assert.strictEqual(elements.validadorPreResumo.textContent, '001234');
  assert.strictEqual(documentMock.activeElement, elements.chaveValor);
  const chave = elements.chaveValor.textContent;
  assert.match(chave, /^00123495\d{5}$/);
  assert.strictEqual(Number(chave[12]), checksum12(chave.slice(0, 12)));

  // Tab e Shift+Tab circulam entre X (#validadorModalFechar) e #chaveValor enquanto modal aberto
  h.dispatchDoc('keydown', { key: 'Tab', shiftKey: false });
  assert.strictEqual(documentMock.activeElement, elements.validadorModalFechar);
  h.dispatchDoc('keydown', { key: 'Tab', shiftKey: false });
  assert.strictEqual(documentMock.activeElement, elements.chaveValor);
  h.dispatchDoc('keydown', { key: 'Tab', shiftKey: true });
  assert.strictEqual(documentMock.activeElement, elements.validadorModalFechar);
  h.dispatchDoc('keydown', { key: 'Tab', shiftKey: true });
  assert.strictEqual(documentMock.activeElement, elements.chaveValor);

  // Clique na chave copia e mostra feedback "Copiada"
  elements.chaveValor.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.strictEqual(elements.validadorCopiaStatus.textContent, 'Copiada');

  // Fechar via botão X limpa entrada e resultado e devolve foco ao input
  elements.validadorModalFechar.dispatch('click');
  assert.strictEqual(elements.validadorModal.classList.contains('active'), false);
  assert.strictEqual(elements.validadorModal.getAttribute('aria-hidden'), 'true');
  assert.strictEqual(elements.preChaveInput.value, '');
  assert.strictEqual(elements.chaveValor.textContent, '');
  assert.strictEqual(elements.validadorCopiaStatus.textContent, '');
  assert.strictEqual(documentMock.activeElement, elements.preChaveInput);

  // Abrir novamente e fechar via Esc
  elements.preChaveInput.value = '133427';
  elements.preChaveInput.dispatch('input');
  assert.strictEqual(elements.validadorModal.classList.contains('active'), true);
  h.dispatchDoc('keydown', { key: 'Escape' });
  assert.strictEqual(elements.validadorModal.classList.contains('active'), false);
  assert.strictEqual(elements.preChaveInput.value, '');
  assert.strictEqual(elements.chaveValor.textContent, '');
  assert.strictEqual(documentMock.activeElement, elements.preChaveInput);

  // Abrir novamente e fechar via clique fora (backdrop do modal)
  elements.preChaveInput.value = '999999';
  elements.preChaveInput.dispatch('input');
  assert.strictEqual(elements.validadorModal.classList.contains('active'), true);
  elements.validadorModal.dispatch('click', { target: elements.validadorModal });
  assert.strictEqual(elements.validadorModal.classList.contains('active'), false);
  assert.strictEqual(elements.preChaveInput.value, '');
  assert.strictEqual(elements.chaveValor.textContent, '');
  assert.strictEqual(documentMock.activeElement, elements.preChaveInput);

  // Cópia da senha do dia pelo pill sobrepõe no mesmo espaço (.copiado)
  elements.validadorSenhaBtn.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.strictEqual(elements.validadorSenhaStatus.textContent, 'Copiada');
  assert.strictEqual(elements.validadorSenhaBtn.classList.contains('copiado'), true);

  // Contexto HTTP sem navigator.clipboard (fallback execCommand OK)
  const hHttp = buildHarness({ hasClipboard: false, execCopyOk: true });
  hHttp.elements.preChaveInput.value = '133427';
  hHttp.elements.preChaveInput.dispatch('input');
  const chaveHttp = hHttp.elements.chaveValor.textContent;
  hHttp.elements.chaveValor.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.strictEqual(hHttp.getCopiedFallback(), chaveHttp);
  assert.strictEqual(hHttp.elements.validadorCopiaStatus.textContent, 'Copiada');

  hHttp.elements.validadorSenhaBtn.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.strictEqual(hHttp.getCopiedFallback(), String(calcularSenhaDiaria(2026, 12, 2)));
  assert.strictEqual(hHttp.elements.validadorSenhaStatus.textContent, 'Copiada');

  // Contexto HTTP com falha também no execCommand (feedback + seleção)
  const hFail = buildHarness({ hasClipboard: false, execCopyOk: false });
  hFail.elements.preChaveInput.value = '133427';
  hFail.elements.preChaveInput.dispatch('input');
  hFail.elements.chaveValor.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.strictEqual(hFail.elements.validadorCopiaStatus.textContent, 'Use Ctrl+C');
  assert.strictEqual(hFail.wasSelected(), true);

  // Virada de dia atualiza senha do dia
  h.setNow(new Date(2026, 11, 3, 0, 1, 0));
  for (const fn of h.winListeners.focus || []) fn();
  assert.strictEqual(h.elements.senhaHojeValor.textContent, String(calcularSenhaDiaria(2026, 12, 3)));

  console.log('OK');
}

runDomTests().catch((err) => {
  console.error(err);
  process.exit(1);
});
