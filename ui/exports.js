const exportStatus = { queued: 'Menunggu', running: 'Sedang render', done: 'Selesai', failed: 'Gagal', cancelled: 'Dibatalkan' };
// Label kualitas ekspor + info encode yang dikirim ke backend (preset CRF/bitrate di render.py)
const EXPORT_QUALITY = {
  '720p':  { label: '720p · Hemat Ukuran', hint: 'CRF 23 · bitrate maks 4 Mbps — file kecil, tetap jernih untuk HP.' },
  '1080p': { label: '1080p · Full HD (Rekomendasi)', hint: 'CRF 20 · bitrate maks 8 Mbps — tajam & seimbang untuk semua platform.' },
  '2k':    { label: '2K · Tinggi', hint: 'CRF 18 · bitrate maks 16 Mbps — detail lebih halus untuk layar besar.' },
  '4k':    { label: '4K · Maksimal', hint: 'CRF 16 · bitrate maks 30 Mbps — kualitas tertinggi, file paling besar.' },
};
let exportTimer;
let exportRequest = 0;

function initExports(clip) {
  clearTimeout(exportTimer);
  $('export-list').replaceChildren();
  function choices(id, options, selected) {
    $(id).replaceChildren(...Object.entries(options).map(([value, label]) =>
      el('label', {}, el('input', { type: 'checkbox', value, checked: selected === value }), label, ' ')));
  }
  choices('export-formats', FORMAT_LABEL, clip.format);
  const q = $('export-quality');
  if (clip.resolution && EXPORT_QUALITY[clip.resolution]) q.value = clip.resolution;
  $('export-quality-hint').textContent = EXPORT_QUALITY[q.value].hint;
  refreshExports(clip.id);
}

$('export-quality').addEventListener('change', () => {
  $('export-quality-hint').textContent = EXPORT_QUALITY[$('export-quality').value].hint;
});

async function refreshExports(cid) {
  if (ED.clip?.id !== cid || !$('view-editor').classList.contains('on')) return;
  const request = ++exportRequest;
  clearTimeout(exportTimer);
  try {
    const jobs = await api(`/clips/${cid}/exports`);
    if (request !== exportRequest || ED.clip?.id !== cid || !$('view-editor').classList.contains('on')) return;
    $('export-list').replaceChildren(...jobs.map(job => {
      const action = ['queued', 'running'].includes(job.status) ? 'cancel' : 'retry';
      const button = job.status === 'done'
        ? el('a', { href: media(`/exports/${job.id}/download`), download: '', class: 'ghost sm' }, 'Unduh MP4')
        : el('button', { class: 'ghost sm', onclick: async () => {
          try { await api(`/exports/${job.id}/${action}`, { method: 'POST' }); }
          catch (e) { toast(e.message, true); }
          refreshExports(cid);
        } }, action === 'cancel' ? 'Batalkan' : 'Coba lagi');
      const size = (FORMAT_SIZES[job.format] || FORMAT_SIZES.vertical)[['720p', '1080p', '2k', '4k'].indexOf(job.resolution)];
      const q = EXPORT_QUALITY[job.resolution];
      const progress = job.status === 'running' ? ` · ${job.progress}%` : '';
      return el('div', {}, `${FORMAT_LABEL[job.format]} · ${q ? q.label : job.resolution} · ${size.join('×')}${progress} · ${exportStatus[job.status]} `,
        job.error || '', button);
    }));
    if (jobs.some(job => ['queued', 'running'].includes(job.status))) {
      exportTimer = setTimeout(() => refreshExports(cid), 1200);
    }
  } catch (e) {
    if (request !== exportRequest || ED.clip?.id !== cid || !$('view-editor').classList.contains('on')) return;
    toast(e.message, true);
    exportTimer = setTimeout(() => refreshExports(cid), 5000);
  }
}

$('export-submit').onclick = async () => {
  const formats = Array.from($('export-formats').querySelectorAll('input:checked'), e => e.value);
  const resolution = $('export-quality').value;
  if (!formats.length) return toast('Pilih minimal satu format.', true);
  const variants = formats.map(format => ({ format, resolution }));
  const cid = ED.clip.id;
  $('export-submit').disabled = true;
  try {
    if (!await edSave(null)) return;
    await api(`/clips/${cid}/exports`, { method: 'POST', body: { variants } });
    await refreshExports(cid);
  } catch (e) { toast(e.message, true); }
  finally { $('export-submit').disabled = false; }
};
