(() => {
  // Freshly imported Stars have placeholder images until Karakeep crawls them.
  // Use the public GitHub social card only while the native cover is missing.
  const failed = new WeakSet();
  const placeholder = 'main img[src*="/blur.avif"], main img[src*="%2Fblur.avif"]';
  function fillCovers() {
    for (const image of document.querySelectorAll(placeholder)) {
      if (failed.has(image)) continue;
      const link = image.closest('.group')?.querySelector('a[href^="https://github.com/"]');
      const repo = link?.getAttribute('href')?.match(/^https:\/\/github\.com\/([\w.-]+\/[\w.-]+)\/?$/)?.[1];
      if (!repo) continue;
      const fallback = 'https://opengraph.githubassets.com/0/' + repo;
      const original = image.getAttribute('src');
      const onError = () => {
        if (image.getAttribute('src') !== fallback) return;
        failed.add(image);
        image.src = original;
      };
      image.addEventListener('error', onError, {once: true});
      image.removeAttribute('srcset');
      image.referrerPolicy = 'no-referrer';
      image.src = fallback;
    }
  }
  let scheduled = false;
  function queueCovers() {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      scheduled = false;
      fillCovers();
    });
  }
  new MutationObserver(queueCovers).observe(document.body, {
    childList: true, subtree: true, attributes: true, attributeFilter: ['src', 'srcset']
  });
  queueCovers();
})();
