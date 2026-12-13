// The microphone's sound, cut into the pieces a spoken conversation sends (sound.ts loads this file).
//
// The browser runs it apart from the page, where sound is made. It is plain JavaScript in a file of its own,
// with nothing imported: the page's content policy takes a script only from the console's own address, and the
// build ships this file as it is.
//
// The browser hands over sound at its own rate, 128 samples at a time. Each piece sent is `size` samples at
// `rate` samples a second: 16-bit, little-endian, one channel. Silence is sent like any other sound, since the
// gateway keeps time by the sound it receives.

// What a microphone that gives nothing is heard as.
const SILENCE = new Float32Array(128);

class Microphone extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const { rate, size } = options.processorOptions;
    // How many of the browser's samples make one sample sent.
    this.step = sampleRate / rate;
    this.size = size;
    this.piece = new DataView(new ArrayBuffer(size * 2));
    this.filled = 0;
    // The browser's samples taken in since the last one sent: their sum and count, and how far they reach into
    // the next step. A sample sent is their mean, which keeps a higher rate's sound from folding into a lower one.
    this.sum = 0;
    this.count = 0;
    this.reach = 0;
    this.last = 0;
  }

  process(inputs) {
    const heard = (inputs[0] && inputs[0][0]) || SILENCE;
    for (let i = 0; i < heard.length; i++) {
      this.sum += heard[i];
      this.count += 1;
      this.reach += 1;
      // More than once for one sample when the browser's rate is the lower one: the last level is sent again.
      while (this.reach >= this.step) {
        this.reach -= this.step;
        if (this.count) this.last = this.sum / this.count;
        this.sum = 0;
        this.count = 0;
        this.put(this.last);
      }
    }
    // Kept running until the page closes the sound.
    return true;
  }

  put(sample) {
    const level = Math.max(-1, Math.min(1, sample));
    this.piece.setInt16(this.filled * 2, Math.round(level * 32767), true);
    this.filled += 1;
    if (this.filled < this.size) return;
    const full = this.piece.buffer;
    this.port.postMessage(full, [full]);
    this.piece = new DataView(new ArrayBuffer(this.size * 2));
    this.filled = 0;
  }
}

registerProcessor("microphone", Microphone);
