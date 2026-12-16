/* A recovery attempt belongs to the current Audio source, not the playlist index. */
function createStreamRecovery(audio, render) {
  const STALL_MS = 5000;
  const ATTEMPT_MS = 12000;
  const CLOCK_STEP = 0.12;
  const RECOVERY_ADVANCE = 0.55;
  let source = null;
  let attempt = null;
  let offer = null;
  let serial = 0;
  let seenProgress = false;
  let progressAt = performance.now();
  let progressPosition = 0;

  function resetClock() {
    progressAt = performance.now();
    progressPosition = audio.currentTime;
  }

  function renderState() {
    render(offer?.message || (attempt ? "Reconnecting to this song…" : ""), Boolean(offer));
  }

  function clear() {
    attempt = offer = null;
    seenProgress = false;
    resetClock();
    renderState();
  }

  function releaseRetrySource() {
    audio.pause();
    audio.removeAttribute("src");
    audio.load(); // stop the failed/cancelled attempt's outstanding network request
  }

  function fail(current) {
    if (attempt !== current || audio.src !== current.url) return;
    attempt = null;
    offer = {
      position: current.savedPosition, duration: current.duration, rate: current.rate,
      message: "This song couldn’t resume. Check your connection, then retry."
    };
    releaseRetrySource();
    resetClock();
    renderState();
  }

  function retry() {
    if (!source || !offer || attempt) return false;
    const url = new URL(source);
    // A new media URL lets a fresh Range request escape a stuck connection or cache.
    url.searchParams.set("__fwmc_retry", Date.now().toString(36) + "-" + (++serial));
    const current = {
      url: url.href, savedPosition: offer.position, duration: offer.duration, rate: offer.rate,
      expires: performance.now() + ATTEMPT_MS, phase: "metadata"
    };
    attempt = current;
    offer = null;
    audio.src = current.url;
    audio.load();
    renderState();
    return true;
  }

  function pause() {
    if (attempt) {
      offer = {
        position: attempt.savedPosition, duration: attempt.duration, rate: attempt.rate,
        message: "Playback paused. Retry to resume this song."
      };
      attempt = null;
      releaseRetrySource();
    } else {
      audio.pause();
    }
    resetClock();
    renderState();
  }

  function seek(position) {
    if (!Number.isFinite(position)) return;
    const wasRetrying = Boolean(attempt);
    // After a failed/cancelled attempt there is no media resource to seek.
    // Update the bookmark and leave the retry explicit.
    if (offer && !audio.src) {
      offer.position = Math.max(0, Math.min(offer.duration, position));
      return;
    }
    clear();
    if (wasRetrying) audio.pause();
    audio.currentTime = Math.max(0, Number.isFinite(audio.duration) ? Math.min(audio.duration, position) : position);
    resetClock();
  }

  audio.addEventListener("seeking", () => {
    if (!attempt) {
      if (audio.src) clear(); // exclude seeks from evidence of movement
    } else if (attempt.phase === "advancing" && Math.abs(audio.currentTime - attempt.position) >= .35) {
      clear(); // a native seek after the internal restore supersedes the attempt
      audio.pause();
    }
  });
  audio.addEventListener("seeked", resetClock);
  audio.addEventListener("play", resetClock);
  audio.addEventListener("error", () => {
    if (attempt && audio.error) fail(attempt);
  });

  setInterval(() => {
    const now = performance.now();
    const position = audio.currentTime;
    const current = attempt;
    if (current) {
      if (audio.src !== current.url) {
        clear();
        return;
      }
      if (audio.error || now >= current.expires) {
        fail(current);
        return;
      }
      if (current.phase === "metadata" && audio.readyState >= 1 && Number.isFinite(audio.duration)) {
        if (current.savedPosition >= audio.duration) {
          fail(current);
          return;
        }
        current.position = current.savedPosition;
        current.phase = "seek";
        audio.currentTime = current.position;
      }
      if (current.phase === "seek" && !audio.seeking && Math.abs(position - current.position) < .35) {
        current.baseline = position;
        current.phase = "advancing";
        audio.playbackRate = current.rate;
        audio.play().catch(() => fail(current));
      } else if (current.phase === "advancing" && !audio.paused && !audio.seeking &&
                 position - current.baseline >= RECOVERY_ADVANCE) {
        attempt = null;
        seenProgress = true;
        resetClock();
        renderState();
      }
      return;
    }
    if (!source || audio.paused || audio.seeking || audio.ended) return;
    if (position >= progressPosition + CLOCK_STEP || position < progressPosition) {
      seenProgress = position > progressPosition || seenProgress;
      resetClock();
      if (offer) {
        offer = null; // the original connection caught up on its own
        renderState();
      }
    } else if (seenProgress && !offer && now - progressAt >= STALL_MS) {
      offer = {position, duration: audio.duration, rate: audio.playbackRate, message: "Playback stalled. Retry this song."};
      renderState();
    }
  }, 200);

  return {
    select(url) {
      clear();
      source = new URL(url, document.baseURI).href;
    },
    clear, retry, pause, seek,
    position: () => attempt?.savedPosition ?? offer?.position ?? audio.currentTime,
    duration: () => attempt?.duration ?? offer?.duration ?? audio.duration,
    isRetrying: () => Boolean(attempt),
    canRetry: () => Boolean(offer)
  };
}
