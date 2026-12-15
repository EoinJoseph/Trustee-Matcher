// Renders tour.html to public/tour/trustee-matcher-tour.mp4 (27 Nov 2026).
//
//   cd frontend && node tour/render.js            # whole video
//   cd frontend && node tour/render.js s4 s5      # re-render only these scenes
//
// Run tour/narrate.py first for the voice-over (optional: without
// build/narration.wav the video is silent with the designed timings).
// Needs Playwright (Chromium) and ffmpeg. Each scene is filmed frame by
// frame into its own .mp4 (tour/build/), then the scenes are joined
// without re-encoding. Edit text and timings in tour.html.

const { chromium } = require("playwright");
const { spawn, execFileSync } = require("child_process");
const fs = require("fs");
const path = require("path");

const FPS = 30;
const HERE = __dirname;
const BUILD = path.join(HERE, "build");
const OUT_DIR = path.join(HERE, "..", "public", "tour");
const OUT = path.join(OUT_DIR, "trustee-matcher-tour.mp4");
const ENC = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", String(FPS)];

function encodeScene(file, frames) {
  // frames: async iterator of JPEG buffers. stdout is ignored, never piped.
  return new Promise(async (resolve, reject) => {
    const tmp = file.replace(/\.mp4$/, ".part.mp4");
    const ff = spawn("ffmpeg", ["-y", "-v", "error", "-f", "image2pipe", "-framerate", String(FPS), "-c:v", "mjpeg", "-i", "-", ...ENC, tmp],
      { stdio: ["pipe", "ignore", "inherit"] });
    ff.on("error", reject);
    ff.on("close", code => {
      if (code === 0) { fs.renameSync(tmp, file); resolve(); } else reject(new Error(`ffmpeg exited ${code} for ${file}`));
    });
    for await (const buf of frames) {
      if (!ff.stdin.write(buf)) await new Promise(r => ff.stdin.once("drain", r));
    }
    ff.stdin.end();
  });
}

(async () => {
  fs.mkdirSync(BUILD, { recursive: true });
  fs.mkdirSync(OUT_DIR, { recursive: true });
  const only = process.argv.slice(2);
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 1280, height: 720 } });
  await page.goto("file://" + path.join(HERE, "tour.html"));
  await page.evaluate(() => document.fonts.ready);
  const tour = await page.evaluate(() => window.TOUR);

  for (const s of tour.scenes) {
    const file = path.join(BUILD, `${s.id}.mp4`);
    if (only.length && !only.includes(s.id)) continue;
    const n = Math.round(s.dur * FPS);
    async function* frames() {
      for (let i = 0; i < n; i++) {
        await page.evaluate(t => window.setTime(t), s.start + i / FPS);
        yield await page.screenshot({ type: "jpeg", quality: 92 });
      }
    }
    const t0 = Date.now();
    await encodeScene(file, frames());
    console.log(`${s.id}: ${n} frames in ${((Date.now() - t0) / 1000).toFixed(1)}s`);
  }
  await browser.close();

  const list = path.join(BUILD, "list.txt");
  fs.writeFileSync(list, tour.scenes.map(s => `file '${path.join(BUILD, s.id + ".mp4")}'`).join("\n") + "\n");
  const tmp = OUT.replace(/\.mp4$/, ".part.mp4");
  const silent = path.join(BUILD, "video.mp4");
  execFileSync("ffmpeg", ["-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", list, "-c", "copy", silent]);
  const voice = path.join(BUILD, "narration.wav");
  const music = path.join(BUILD, "music.wav");
  // Voice: gentle clean-up and a touch of room so it isn't bone-dry.
  const VOICE_FX = "highpass=f=70,acompressor=threshold=-20dB:ratio=2:attack=15:release=200,aecho=0.8:0.7:18|34:0.05|0.03,loudnorm=I=-16:TP=-1.5:LRA=9,aresample=48000";
  if (fs.existsSync(voice) && fs.existsSync(music)) {
    // Voice-over plus the soft music bed from narrate.py, the music
    // ducking under the voice. Video copied as is.
    execFileSync("ffmpeg", ["-y", "-v", "error", "-i", silent, "-i", voice, "-i", music,
      "-filter_complex",
      `[1:a]${VOICE_FX},asplit=2[v][key];[2:a]aresample=48000,loudnorm=I=-27:TP=-3,aresample=48000[m];[m][key]sidechaincompress=threshold=0.03:ratio=4:attack=30:release=500[md];[v][md]amix=inputs=2:normalize=0:duration=first,alimiter=limit=0.89[a]`,
      "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-shortest", "-movflags", "+faststart", tmp]);
  } else if (fs.existsSync(voice)) {
    execFileSync("ffmpeg", ["-y", "-v", "error", "-i", silent, "-i", voice, "-map", "0:v", "-map", "1:a",
      "-c:v", "copy", "-af", VOICE_FX,
      "-c:a", "aac", "-b:a", "160k", "-ar", "48000", "-shortest", "-movflags", "+faststart", tmp]);
  } else {
    execFileSync("ffmpeg", ["-y", "-v", "error", "-i", silent, "-c", "copy", "-movflags", "+faststart", tmp]);
  }
  fs.renameSync(tmp, OUT);
  execFileSync("ffmpeg", ["-y", "-v", "error", "-ss", "1.8", "-i", OUT, "-frames:v", "1", "-q:v", "3", path.join(OUT_DIR, "poster.jpg")]);
  console.log("Wrote", OUT);
})().catch(e => { console.error(e); process.exit(1); });
