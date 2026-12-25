/* Connection guides: photos and videos of each guide (upload, order, preview, remove). */
(function (root) {
  'use strict';

  var MAX_MEDIA = 10;
  // Same drawings as icon('chev-up'), icon('chev-down') and icon('trash') in _icons.html.
  var ICON_UP = '<svg class="btn-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 15l6-6 6 6"/></svg>';
  var ICON_DOWN = '<svg class="btn-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6"/></svg>';
  var ICON_TRASH = '<svg class="btn-ico" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 7h16M10 11v6M14 11v6M6 7l1 12a2 2 0 0 0 2 2h6a2 2 0 0 0 2-2l1-12M9 7V4h6v3"/></svg>';

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
  }

  function itemLabel(item, index) {
    var kind = item.kind === 'video' ? 'ویدیو' : 'عکس';
    return (item.kind === 'video' ? '🎬 ' : '🖼 ') + kind + ' ' + (index + 1);
  }

  function itemHtml(item, index, count) {
    var label = esc(itemLabel(item, index));
    var note = item.missing
      ? '<span class="guides-media-missing">فایل ندارد، دوباره آپلود کنید</span>'
      : item.from_bot
        ? '<span class="muted">از ربات</span>'
        : '';
    var name = item.preview
      ? '<a href="' + esc(item.preview) + '" target="_blank" rel="noopener">' + label + '</a>'
      : '<span>' + label + '</span>';
    return (
      '<li class="guides-media-item" data-media-id="' + esc(item.id) + '">' +
        name + note +
        '<span class="guides-media-actions">' +
          '<button type="button" class="btn btn-sm" data-media-move="up" aria-label="جابه‌جایی به قبل"' + (index === 0 ? ' disabled' : '') + '>' + ICON_UP + '</button>' +
          '<button type="button" class="btn btn-sm" data-media-move="down" aria-label="جابه‌جایی به بعد"' + (index === count - 1 ? ' disabled' : '') + '>' + ICON_DOWN + '</button>' +
          '<button type="button" class="btn btn-danger btn-sm" data-media-delete aria-label="حذف ' + label + '">' + ICON_TRASH + 'حذف</button>' +
        '</span>' +
      '</li>'
    );
  }

  /** Markup for one guide's media block; ``status`` is a message shown under the list. */
  function mediaBlockHtml(media, status) {
    var list = Array.isArray(media) ? media : [];
    var items = list.map(function (item, index) { return itemHtml(item, index, list.length); }).join('');
    var full = list.length >= MAX_MEDIA;
    return (
      '<fieldset class="guides-media-box"><legend>عکس و ویدیو (حداکثر ' + MAX_MEDIA + ' فایل)</legend>' +
        (items ? '<ul class="guides-media-list">' + items + '</ul>' : '<p class="muted">هنوز فایلی اضافه نشده است.</p>') +
        (full
          ? ''
          : '<label class="upload-box is-row">' +
              '<input type="file" accept="image/jpeg,image/png,image/webp,video/mp4" data-media-upload />' +
              '<span class="upload-face"><span class="upload-art upload-art--photo" aria-hidden="true"><i></i><i></i><i>' +
                '<svg viewBox="0 0 24 24"><path d="M6.5 4.5h11a3 3 0 0 1 3 3v9a3 3 0 0 1-3 3h-11a3 3 0 0 1-3-3v-9a3 3 0 0 1 3-3zM4 16l4.5-4.5 4 4 2.5-2.5 5 5M15.5 9h.01"/></svg></i>' +
                '<b><svg viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></svg></b></span>' +
              '<span class="upload-box-title">عکس یا ویدیو</span>' +
              '<span class="upload-box-hint">JPG، PNG، WEBP یا MP4</span>' +
              '<span class="upload-pick">افزودن</span></span>' +
            '</label>') +
        '<p class="muted">عکس تا ۱۰ مگابایت، ویدیوی MP4 تا ۵۰ مگابایت. برای آموزش تازه، اول تنظیمات را ذخیره کنید.</p>' +
        (status ? '<p class="guides-media-status" role="status">' + esc(status) + '</p>' : '') +
      '</fieldset>'
    );
  }

  var api = { mediaBlockHtml: mediaBlockHtml, MAX_MEDIA: MAX_MEDIA };
  if (typeof module !== 'undefined' && module.exports) { module.exports = api; return; }

  function parseMap(raw) {
    try {
      var data = JSON.parse(raw || '{}');
      return data && typeof data === 'object' && !Array.isArray(data) ? data : {};
    } catch (_) {
      return {};
    }
  }

  function setup(editor) {
    var base = editor.getAttribute('data-guides-media-base');
    if (!base || editor.__guideMedia) return;
    var state = { media: parseMap(editor.getAttribute('data-guides-media')), status: {} };
    editor.__guideMedia = state;

    function renderSlots() {
      editor.querySelectorAll('[data-guides-row]').forEach(function (row) {
        var slot = row.querySelector('[data-guides-media-slot]');
        var id = row.getAttribute('data-guides-id');
        if (slot) slot.innerHTML = mediaBlockHtml(state.media[id], state.status[id]);
      });
    }

    function send(action, guideId, fields) {
      var body = new FormData();
      body.append('guide_id', guideId);
      Object.keys(fields).forEach(function (key) { body.append(key, fields[key]); });
      state.status[guideId] = action === 'upload' ? 'در حال آپلود…' : '';
      renderSlots();
      return fetch(base + '/' + action, { method: 'POST', body: body })
        .then(function (resp) { return resp.json().catch(function () { return { ok: false }; }); })
        .then(function (data) {
          if (data && data.ok) {
            state.media[guideId] = data.media || [];
            state.status[guideId] = action === 'upload' ? 'فایل اضافه شد.' : '';
          } else {
            state.status[guideId] = (data && data.error) || 'انجام نشد. دوباره تلاش کنید.';
          }
        })
        .catch(function () { state.status[guideId] = 'ارتباط با سرور برقرار نشد.'; })
        .then(renderSlots);
    }

    editor.addEventListener('change', function (event) {
      var input = event.target.closest('[data-media-upload]');
      if (!input || !input.files || !input.files[0]) return;
      event.stopPropagation();
      var row = input.closest('[data-guides-row]');
      send('upload', row.getAttribute('data-guides-id'), { file: input.files[0] });
    });
    editor.addEventListener('click', function (event) {
      var button = event.target.closest('[data-media-move], [data-media-delete]');
      if (!button) return;
      event.preventDefault();
      var row = button.closest('[data-guides-row]');
      var item = button.closest('[data-media-id]');
      var guideId = row.getAttribute('data-guides-id');
      var mediaId = item.getAttribute('data-media-id');
      if (button.hasAttribute('data-media-delete')) {
        if (!window.confirm('این فایل از آموزش حذف شود؟ این کار برگشت ندارد.')) return;
        send('delete', guideId, { media_id: mediaId });
        return;
      }
      send('move', guideId, { media_id: mediaId, direction: button.getAttribute('data-media-move') });
    });
    editor.addEventListener('guides-rendered', renderSlots);
    renderSlots();
  }

  function init() {
    document.querySelectorAll('[data-guides-editor]').forEach(setup);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})(typeof window !== 'undefined' ? window : globalThis);
