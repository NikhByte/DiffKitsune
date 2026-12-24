// Copy buttons beside the install commands.
for (const button of document.querySelectorAll('.copy')) {
  button.addEventListener('click', async () => {
    const code = document.getElementById(button.dataset.copy);
    let copied = true;
    try { await navigator.clipboard.writeText(code.textContent); } catch { copied = false; }
    if (!copied) getSelection().selectAllChildren(code);
    button.textContent = copied ? 'Copied' : 'Selected';
    setTimeout(() => { button.textContent = 'Copy'; }, 1600);
  });
}

// Chapter buttons under the video jump to that part of the tour.
const video = document.querySelector('.film video');
for (const chapter of document.querySelectorAll('.chapter')) {
  chapter.addEventListener('click', () => {
    const seek = () => { video.currentTime = Number(chapter.dataset.seek); };
    if (video.readyState) seek();
    else video.addEventListener('loadedmetadata', seek, { once: true });
    video.play();
  });
}
