function modulo10(str7) {
  const d = str7.split('').map(Number);
  const sumOdd = d[0] + d[2] + d[4] + d[6];
  const sumEven = d[1] + d[3] + d[5];
  const total = sumOdd * 3 + sumEven;
  const rem = total % 10;
  return rem === 0 ? 0 : 10 - rem;
}

function checksum12(str12) {
  const weights = [1, 3, 1, 3, 1, 3, 1, 3, 1, 3, 1, 3];
  let sum = 0;
  for (let i = 0; i < 12; i++) {
    sum += parseInt(str12[i], 10) * weights[i];
  }
  const rem = sum % 10;
  return rem === 0 ? 0 : 10 - rem;
}

function gerarChaveCliente(preChave) {
  const d1 = modulo10(preChave + '9');
  const mid4 = Math.floor(Math.random() * 10000).toString().padStart(4, '0');
  const str12 = preChave + '9' + d1 + mid4;
  const d13 = checksum12(str12);
  return str12 + d13;
}

function calcularSenhaDiaria(ano, mes, dia) {
  const mUnits = mes % 10;
  const mTens = Math.floor(mes / 10);
  const base = (ano * 10) + mUnits;
  const diaInvertido = parseInt(dia.toString().split('').reverse().join(''), 10);
  if (dia < 10) {
    return (base * dia * 10000) + (mTens * dia * 1000) + (dia * dia * 10);
  } else {
    return (base * diaInvertido * 1000) + (mTens * diaInvertido * 100) + (diaInvertido * dia);
  }
}

function iniciarValidador() {
  if (typeof document === 'undefined') return;

  const preInput = document.getElementById('preChaveInput');
  const resultadoChave = document.getElementById('resultadoChave');
  const chaveValor = document.getElementById('chaveValor');
  const dataHoje = document.getElementById('dataHoje');
  const senhaHojeValor = document.getElementById('senhaHojeValor');
  const copiarSenha = document.getElementById('copiarSenha');
  const copiarChave = document.getElementById('copiarChave');

  if (!preInput || !resultadoChave || !chaveValor || !dataHoje || !senhaHojeValor) return;

  let dataAtiva = '';

  function atualizarSenhaDia() {
    const agora = new Date();
    const chaveData = agora.toDateString();
    if (chaveData === dataAtiva) return;
    dataAtiva = chaveData;

    const ano = agora.getFullYear();
    const mes = agora.getMonth() + 1;
    const dia = agora.getDate();
    const mesTexto = String(mes).padStart(2, '0');
    const diaTexto = String(dia).padStart(2, '0');

    dataHoje.dateTime = `${ano}-${mesTexto}-${diaTexto}`;
    dataHoje.textContent = `${diaTexto}/${mesTexto}/${ano}`;
    senhaHojeValor.textContent = String(calcularSenhaDiaria(ano, mes, dia));
  }

  function aoDigitarPreChave() {
    const digitos = preInput.value.replace(/\D/g, '').slice(0, 6);
    preInput.value = digitos;

    if (digitos.length === 6) {
      chaveValor.textContent = gerarChaveCliente(digitos);
      resultadoChave.hidden = false;
    } else {
      chaveValor.textContent = '';
      resultadoChave.hidden = true;
    }
  }

  async function copiarTextoBotao(botao, origem) {
    const texto = origem.textContent;
    if (!texto) return;

    let copiado = false;
    if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
      try {
        await navigator.clipboard.writeText(texto);
        copiado = true;
      } catch {
        copiado = false;
      }
    }

    if (!copiado && typeof document !== 'undefined' && document.body && typeof document.createElement === 'function') {
      const aux = document.createElement('textarea');
      const focoAnterior = document.activeElement;
      aux.value = texto;
      aux.setAttribute('readonly', '');
      aux.setAttribute('aria-hidden', 'true');
      aux.style.position = 'fixed';
      aux.style.left = '-9999px';
      aux.style.top = '0';
      aux.style.opacity = '0';
      document.body.appendChild(aux);
      try {
        aux.focus();
        aux.select();
        if (typeof aux.setSelectionRange === 'function') {
          aux.setSelectionRange(0, texto.length);
        }
        copiado = Boolean(document.execCommand && document.execCommand('copy'));
      } catch {
        copiado = false;
      } finally {
        aux.remove();
        if (focoAnterior && typeof focoAnterior.focus === 'function') {
          focoAnterior.focus();
        }
      }
    }

    if (!copiado && typeof window !== 'undefined' && typeof window.getSelection === 'function' && typeof document !== 'undefined' && typeof document.createRange === 'function') {
      const sel = window.getSelection();
      if (sel) {
        const range = document.createRange();
        range.selectNodeContents(origem);
        sel.removeAllRanges();
        sel.addRange(range);
      }
    }

    const original = botao.dataset?.rotuloOriginal || botao.textContent;
    if (botao.dataset) {
      botao.dataset.rotuloOriginal = original;
    }
    if (botao._timerCopia) {
      clearTimeout(botao._timerCopia);
    }
    botao.textContent = copiado ? 'Copiado' : 'Use Ctrl+C';
    botao._timerCopia = setTimeout(() => {
      botao.textContent = original;
      delete botao._timerCopia;
    }, copiado ? 1800 : 2500);
  }

  preInput.addEventListener('input', aoDigitarPreChave);

  if (copiarSenha) {
    copiarSenha.addEventListener('click', () => {
      atualizarSenhaDia();
      copiarTextoBotao(copiarSenha, senhaHojeValor);
    });
  }

  if (copiarChave) {
    copiarChave.addEventListener('click', () => {
      copiarTextoBotao(copiarChave, chaveValor);
    });
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('focus', atualizarSenhaDia);
    setInterval(atualizarSenhaDia, 15000);
  }
  document.addEventListener('visibilitychange', atualizarSenhaDia);
  atualizarSenhaDia();
}

if (typeof document !== 'undefined') {
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', iniciarValidador);
  } else {
    iniciarValidador();
  }
}

if (typeof module !== 'undefined' && module.exports) {
  module.exports = {
    modulo10,
    checksum12,
    gerarChaveCliente,
    calcularSenhaDiaria,
    iniciarValidador,
  };
}
