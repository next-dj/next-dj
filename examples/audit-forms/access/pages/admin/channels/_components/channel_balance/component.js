Next.partial.onMount("[data-channel-meter]", (meter) => {
  meter.style.width = `${meter.dataset.share}%`;
});
