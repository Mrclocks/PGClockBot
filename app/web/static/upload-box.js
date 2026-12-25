/* The chosen photo or file of an upload box (DESIGN_SYSTEM.md §9): its picture, name and size, and × to take it back.
   The box before a choice is written by upload_face() in _upload_box.html. */
(function (root) {
  'use strict';

  var FILE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 3.5h7l4.5 4.5V19a1.5 1.5 0 0 1-1.5 1.5H7A1.5 1.5 0 0 1 5.5 19V5A1.5 1.5 0 0 1 7 3.5zM14 3.5V8h4.5M9 13h6M9 16.5h4"/></svg>';
  var CLOSE_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
  var KILO = 1024;
  // Only pictures every browser draws; any other file gets the file mark.
  var PICTURE = /^image\/(png|jpeg|webp|gif)$/;

  function sizeText(bytes) {
    var size = Number(bytes) || 0;
    var isMega = size >= KILO * KILO;
    var amount = isMega ? Math.round(size / KILO / KILO * 10) / 10 : Math.max(1, Math.round(size / KILO));
    return amount.toLocaleString('fa-IR') + (isMega ? ' مگابایت' : ' کیلوبایت');
  }

  function progressText(percent) {
    return 'در حال فرستادن، ' + Math.round(percent).toLocaleString('fa-IR') + '٪';
  }

  function isPicture(file) { return PICTURE.test(String((file && file.type) || '')); }

  var api = { sizeText: sizeText, progressText: progressText, isPicture: isPicture };
  if (typeof module !== 'undefined' && module.exports) { module.exports = api; return; }

  var doc = root.document;

  function element(tag, className, text) {
    var node = doc.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  }

  function pictureOf(file) {
    if (!isPicture(file)) {
      var mark = element('span', 'upload-chosen-pic');
      mark.innerHTML = FILE_ICON;
      return mark;
    }
    var image = element('img', 'upload-chosen-pic');
    var address = root.URL.createObjectURL(file);
    image.alt = '';
    image.onload = image.onerror = function () { root.URL.revokeObjectURL(address); };
    image.src = address;
    return image;
  }

  function takeBack(event) {
    event.preventDefault();
    var input = event.currentTarget.closest('.upload-box').querySelector('input[type="file"]');
    input.value = '';
    input.dispatchEvent(new root.Event('change', { bubbles: true }));
    input.focus();
  }

  function chosenRow(files) {
    var row = element('span', 'upload-chosen');
    var words = element('span', 'upload-chosen-text');
    var name = element('strong', '', files.length > 1 ? files.length.toLocaleString('fa-IR') + ' فایل' : files[0].name);
    name.dir = 'auto';
    var total = files.reduce(function (sum, file) { return sum + file.size; }, 0);
    words.append(name, element('span', 'upload-chosen-size', sizeText(total)), element('span', 'upload-chosen-swap', 'تعویض'));
    var drop = element('button', 'upload-chosen-drop');
    drop.type = 'button';
    drop.setAttribute('aria-label', 'برداشتن فایل');
    drop.innerHTML = CLOSE_ICON;
    drop.addEventListener('click', takeBack);
    row.append(pictureOf(files[0]), words, drop);
    return row;
  }

  function show(input) {
    var box = input.closest('.upload-box');
    if (!box) return;
    var old = box.querySelector('.upload-chosen');
    if (old) old.remove();
    var files = Array.from(input.files || []);
    box.classList.toggle('has-file', files.length > 0);
    if (files.length) input.after(chosenRow(files));
  }

  doc.addEventListener('change', function (event) {
    if (event.target && event.target.type === 'file') show(event.target);
  });
  doc.addEventListener('reset', function (event) {
    root.setTimeout(function () { event.target.querySelectorAll('.upload-box input[type="file"]').forEach(show); }, 0);
  });

  /** The words beside the bar while a chosen file is on its way. */
  api.showProgress = function (box, percent) {
    var size = box.querySelector('.upload-chosen-size');
    if (size) size.textContent = progressText(percent);
  };
  root.PGClockUploadBox = api;
})(typeof window !== 'undefined' ? window : globalThis);
