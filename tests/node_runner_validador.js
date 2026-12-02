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

// 2. Contrato de input automático no 6º dígito, zero inicial preservado e limpeza ao reduzir
function createEl(tag = 'div') {
  const listeners = {};
  const attrs = {};
  return {
    tagName: tag.toUpperCase(),
    textContent: '',
    value: '',
    hidden: false,
    dateTime: '',
    dataset: {},
    style: {},
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k]; },
    focus() {},
    select() {},
    setSelectionRange() {},
    appendChild() {},
    remove() {},
    addEventListener(type, fn) {
      listeners[type] = listeners[type] || [];
      listeners[type].push(fn);
    },
    dispatch(type, extra = {}) {
      const ev = Object.assign({ preventDefault() {}, target: this }, extra);
      for (const fn of listeners[type] || []) fn(ev);
      return ev;
    },
  };
}

function buildHarness({ fakeNow = new Date(2026, 11, 2, 10, 0, 0), hasClipboard = true, execCopyOk = false } = {}) {
  const elements = {
    preChaveInput: createEl('input'),
    resultadoChave: createEl('div'),
    chaveValor: createEl('div'),
    dataHoje: createEl('time'),
    senhaHojeValor: createEl('div'),
    copiarSenha: createEl('button'),
    copiarChave: createEl('button'),
  };
  elements.resultadoChave.hidden = true;
  elements.copiarSenha.textContent = 'Copiar';
  elements.copiarChave.textContent = 'Copiar';

  const winListeners = {};
  let currentNow = fakeNow;
  function FakeDate(...args) {
    if (args.length === 0) return new Date(currentNow.getTime());
    return new Date(...args);
  }
  FakeDate.now = () => currentNow.getTime();

  let selectionCalled = false;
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
    document: {
      readyState: 'complete',
      activeElement: elements.preChaveInput,
      body: createEl('body'),
      getElementById: (id) => elements[id] || null,
      createElement: (tag) => createEl(tag),
      createRange: () => ({ selectNodeContents: () => {} }),
      execCommand: () => execCopyOk,
      addEventListener: () => {},
    },
  };
  vm.runInNewContext(code, sandbox);
  return {
    elements,
    winListeners,
    setNow: (d) => { currentNow = d; },
    wasSelected: () => selectionCalled,
  };
}

async function runDomTests() {
  const h = buildHarness();
  const { elements } = h;

  // Render inicial da senha do dia
  assert.strictEqual(elements.dataHoje.dateTime, '2026-12-02');
  assert.strictEqual(elements.dataHoje.textContent, '02/12/2026');
  assert.strictEqual(elements.senhaHojeValor.textContent, String(calcularSenhaDiaria(2026, 12, 2)));
  assert.strictEqual(elements.resultadoChave.hidden, true);

  // Menos de 6 dígitos com zero inicial e caracteres inválidos: filtra e não gera
  elements.preChaveInput.value = '00a1b2';
  elements.preChaveInput.dispatch('input');
  assert.strictEqual(elements.preChaveInput.value, '0012');
  assert.strictEqual(elements.resultadoChave.hidden, true);
  assert.strictEqual(elements.chaveValor.textContent, '');

  // 6º dígito no evento input gera automaticamente preservando zeros iniciais
  elements.preChaveInput.value = '001234';
  elements.preChaveInput.dispatch('input');
  assert.strictEqual(elements.preChaveInput.value, '001234');
  assert.strictEqual(elements.resultadoChave.hidden, false);
  const chaveZeroInicial = elements.chaveValor.textContent;
  assert.match(chaveZeroInicial, /^00123495\d{5}$/);
  assert.strictEqual(Number(chaveZeroInicial[12]), checksum12(chaveZeroInicial.slice(0, 12)));

  // Ao reduzir entrada para < 6 dígitos, limpa o resultado
  elements.preChaveInput.value = '00123';
  elements.preChaveInput.dispatch('input');
  assert.strictEqual(elements.resultadoChave.hidden, true);
  assert.strictEqual(elements.chaveValor.textContent, '');

  // Ao colar mais de 6 dígitos, limita a 6 e gera automaticamente
  elements.preChaveInput.value = '133427999';
  elements.preChaveInput.dispatch('input');
  assert.strictEqual(elements.preChaveInput.value, '133427');
  assert.strictEqual(elements.resultadoChave.hidden, false);
  const chavePadrao = elements.chaveValor.textContent;
  assert.match(chavePadrao, /^13342791\d{5}$/);
  assert.strictEqual(Number(chavePadrao[12]), checksum12(chavePadrao.slice(0, 12)));

  // Cópia com clipboard disponível
  elements.copiarChave.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.strictEqual(elements.copiarChave.textContent, 'Copiado');

  // Cópia em contexto HTTP sem navigator.clipboard (fallback execCommand OK)
  const hHttpOk = buildHarness({ hasClipboard: false, execCopyOk: true });
  hHttpOk.elements.copiarSenha.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.strictEqual(hHttpOk.elements.copiarSenha.textContent, 'Copiado');

  // Cópia em contexto HTTP sem navigator.clipboard e sem execCommand (feedback + seleção)
  const hHttpFail = buildHarness({ hasClipboard: false, execCopyOk: false });
  hHttpFail.elements.copiarSenha.dispatch('click');
  await new Promise((r) => setTimeout(r, 0));
  assert.strictEqual(hHttpFail.elements.copiarSenha.textContent, 'Use Ctrl+C');
  assert.strictEqual(hHttpFail.wasSelected(), true);

  // Virada de dia opcional
  h.setNow(new Date(2026, 11, 3, 0, 1, 0));
  for (const fn of h.winListeners.focus || []) fn();
  assert.strictEqual(elements.dataHoje.dateTime, '2026-12-03');
  assert.strictEqual(elements.dataHoje.textContent, '03/12/2026');
  assert.strictEqual(elements.senhaHojeValor.textContent, String(calcularSenhaDiaria(2026, 12, 3)));

  console.log('OK');
}

runDomTests().catch((err) => {
  console.error(err);
  process.exit(1);
});
