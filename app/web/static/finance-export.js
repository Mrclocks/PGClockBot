/* «خروجی اکسل»: on a phone that can share files, build the file in the background and hand it to the share sheet.
   An installed iPhone panel otherwise navigates to the file preview and has no way back. Every other browser keeps
   the plain download, and any answer this script does not expect falls back to it too. */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  } else {
    api.init(root.document, root.navigator, root);
  }
})(typeof window !== 'undefined' ? window : this, function () {
  'use strict';

  var BUILDING_LABEL = 'در حال ساخت فایل…';
  var FAILED_MESSAGE = 'ساخت فایل انجام نشد؛ دوباره تلاش کنید.';
  var FALLBACK_NAME = 'finance-export';

  function filenameFrom(disposition) {
    var match = /filename="?([^";]+)"?/i.exec(String(disposition || ''));
    var name = match ? match[1].trim() : '';
    return /^[A-Za-z0-9._-]+$/.test(name) ? name : FALLBACK_NAME;
  }

  function canShareFiles(nav, FileCtor) {
    if (!nav || typeof nav.share !== 'function' || typeof nav.canShare !== 'function' || typeof FileCtor !== 'function') {
      return false;
    }
    try {
      return nav.canShare({ files: [new FileCtor([''], 'probe.csv', { type: 'text/csv' })] });
    } catch (err) {
      return false;
    }
  }

  /* Desktop browsers can share too, but a download is what a desktop user expects. */
  function shouldShare(env) {
    return Boolean(env.canShareFiles && (env.coarsePointer || env.standalone));
  }

  /* What a fetched answer is: a file, a refusal with a reason, or something to leave to the plain download. */
  function classify(status, contentType) {
    var type = String(contentType || '').toLowerCase();
    if (type.indexOf('application/json') === 0) return status >= 400 ? 'refused' : 'unexpected';
    if (status === 200 && type && type.indexOf('text/html') !== 0) return 'file';
    return 'unexpected';
  }

  function refusalMessage(body) {
    return body && typeof body.error === 'string' && body.error.trim() ? body.error.trim() : FAILED_MESSAGE;
  }

  function exportUrl(form) {
    var params = new URLSearchParams(new FormData(form));
    return form.getAttribute('action') + '?' + params.toString();
  }

  function init(doc, nav, win) {
    var form = doc.querySelector('[data-finance-export]');
    if (!form) return;
    var media = win.matchMedia ? win.matchMedia.bind(win) : function () { return { matches: false }; };
    var env = {
      canShareFiles: canShareFiles(nav, win.File),
      coarsePointer: media('(pointer: coarse)').matches,
      standalone: media('(display-mode: standalone)').matches || nav.standalone === true,
    };
    if (!shouldShare(env)) return;

    /* The modal script moves a pinned footer out of the form, so its buttons are found in the modal. */
    var scope = form.closest('.ui-modal') || form;
    var build = scope.querySelector('[data-export-build]');
    var buildLabel = scope.querySelector('[data-export-build-label]');
    var share = scope.querySelector('[data-export-share]');
    var errorBox = scope.querySelector('[data-export-error]');
    if (!build || !buildLabel || !share || !errorBox) return;
    var idleLabel = buildLabel.textContent;
    var file = null;

    function showError(message) {
      errorBox.textContent = message;
      errorBox.hidden = !message;
    }

    function setBuilding(isBuilding) {
      build.disabled = isBuilding;
      if (isBuilding) build.setAttribute('aria-busy', 'true');
      else build.removeAttribute('aria-busy');
      buildLabel.textContent = isBuilding ? BUILDING_LABEL : idleLabel;
    }

    function setReady(readyFile) {
      file = readyFile;
      build.hidden = Boolean(file);
      share.hidden = !file;
      if (file) share.focus();
    }

    function plainDownload() {
      setBuilding(false);
      form.submit();
    }

    async function buildFile() {
      var response = await fetch(exportUrl(form), {
        credentials: 'same-origin',
        headers: { Accept: 'application/json, */*;q=0.1' },
      });
      var kind = classify(response.status, response.headers.get('content-type'));
      if (kind === 'refused') {
        showError(refusalMessage(await response.json().catch(function () { return null; })));
        setBuilding(false);
        return;
      }
      if (kind !== 'file') {
        plainDownload();
        return;
      }
      var blob = await response.blob();
      var name = filenameFrom(response.headers.get('content-disposition'));
      setBuilding(false);
      setReady(new win.File([blob], name, { type: blob.type }));
    }

    function saveWithLink(readyFile) {
      var url = win.URL.createObjectURL(readyFile);
      var link = doc.createElement('a');
      link.href = url;
      link.download = readyFile.name;
      doc.body.appendChild(link);
      link.click();
      link.remove();
      win.setTimeout(function () { win.URL.revokeObjectURL(url); }, 60000);
    }

    form.addEventListener('submit', function (event) {
      event.preventDefault();
      showError('');
      setBuilding(true);
      buildFile().catch(function () {
        setBuilding(false);
        showError(FAILED_MESSAGE);
      });
    });

    share.addEventListener('click', function () {
      if (!file) return;
      var readyFile = file;
      nav.share({ files: [readyFile] }).catch(function (err) {
        if (err && err.name === 'AbortError') return;
        saveWithLink(readyFile);
      });
    });

    /* A changed choice makes the built file stale: the next tap builds again. */
    form.addEventListener('change', function () {
      if (file) setReady(null);
    });
  }

  return {
    filenameFrom: filenameFrom,
    canShareFiles: canShareFiles,
    shouldShare: shouldShare,
    classify: classify,
    refusalMessage: refusalMessage,
    init: init,
  };
});
