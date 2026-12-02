// Catálogo: «Cargar más» (y scroll infinito) pidiendo fragmentos HTML al servidor con el cursor de DynamoDB.
(function () {
  const rejilla = document.getElementById('rejilla');
  const boton = document.getElementById('cargar-mas');
  const contador = document.getElementById('contador-mostrados');
  function actualizarContador() {
    if (contador && rejilla) contador.textContent = 'Mostrando ' + rejilla.querySelectorAll('.tarjeta').length.toLocaleString('es-MX') + ' productos';
  }
  actualizarContador();
  if (!rejilla || !boton) return;
  let cargando = false;
  function cursorActual() {
    const t = rejilla.querySelectorAll('template.siguiente-cursor');
    return t.length ? t[t.length - 1].dataset.cursor : '';
  }
  async function cargar() {
    const cursor = cursorActual();
    if (cargando || !cursor) return;
    cargando = true; boton.disabled = true; boton.innerHTML = '<span class="spinner-border spinner-border-sm"></span> Cargando…';
    const url = new URL(rejilla.dataset.url, window.location.origin);
    url.searchParams.set('cursor', cursor);
    try {
      const resp = await fetch(url, { headers: { 'X-Requested-With': 'fetch' } });
      rejilla.insertAdjacentHTML('beforeend', await resp.text());
    } finally {
      cargando = false; boton.disabled = false;
      boton.innerHTML = '<i class="bi bi-arrow-down-circle"></i> Cargar más productos';
      if (!cursorActual()) boton.remove();
      actualizarContador();
    }
  }
  boton.addEventListener('click', cargar);
  new IntersectionObserver(e => { if (e[0].isIntersecting) cargar(); }, { rootMargin: '400px' }).observe(boton);
})();

// Detalle de producto: miniaturas y cambio de precio al elegir variante.
document.querySelectorAll('.miniatura').forEach(m => m.addEventListener('click', () => {
  document.getElementById('img-principal').src = m.dataset.src;
  document.querySelectorAll('.miniatura').forEach(x => x.classList.remove('activa'));
  m.classList.add('activa');
}));
document.querySelectorAll('input.variante').forEach(r => r.addEventListener('change', () => {
  document.getElementById('precio').textContent = r.dataset.precio;
  const s = parseInt(r.dataset.stock, 10);
  document.getElementById('stock').innerHTML = s > 0 ? '<span class="text-success">' + s + ' disponibles</span>' : '<span class="text-danger">Agotado</span>';
}));
