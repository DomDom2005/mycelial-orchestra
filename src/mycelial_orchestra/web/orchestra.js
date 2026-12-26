// Orkiestra: kazde pudelko ma instrument, suwak glosnosci i wlasny tor dzwieku.
// Brzmienia opisuje serwer (orchestra.py), a plik WAV sklada je z tych samych liczb.

const VIBRATO_HZ = 5;
const VOLUME = 0.2; // jedna nuta pelna sila, zanim zadziala suwak
const SEND_EVERY_MS = 150;
const gainOf = (volume) => (volume / 100) ** 2; // tak samo liczy Seat.gain

export class Orchestra {
  constructor({ root, note, el, command, listen, recording }) {
    Object.assign(this, { root, note, el, command, listen, recording });
    this.seats = [];
    this.sounds = new Map();
    this.on = false;
    this.context = null;
  }

  // ------------------------------------------------------------- pulpit ---
  build(channels, instruments, state) {
    const { el } = this;
    this.sounds = new Map(instruments.map((i) => [i.id, i]));
    const old = this.seats;
    this.seats = channels.map((channel, index) => {
      const select = el("select", {}, ...instruments.map((i) => el("option", { value: i.id }, i.label)));
      select.setAttribute("aria-label", `Instrument pudełka ${channel.name}`);
      const slider = el("input", { type: "range", min: 0, max: 100, step: 5 });
      slider.setAttribute("aria-label", `Głośność pudełka ${channel.name}`);
      const value = el("output");
      const preview = el("button", { type: "button", title: "Posłuchaj instrumentu" }, "▶");
      preview.setAttribute("aria-label", `Posłuchaj instrumentu pudełka ${channel.name}`);
      const root = el("div", { className: channel.group === "live" ? "seat live" : "seat" },
        el("header", {}, el("b", {}, channel.name), el("span", {}, channel.subtitle)),
        el("div", { className: "choice" }, select, preview),
        el("div", { className: "volume" }, slider, value));
      // strona laczy sie czasem drugi raz: tor dzwieku zostaje ten sam
      const seat = { name: channel.name, root, select, slider, value, out: old[index]?.out, unsaved: 0 };
      select.onchange = () => {
        this.send(seat, { instrument: select.value });
        if (this.on) this.preview(seat);
      };
      slider.oninput = () => { this.setVolume(seat); this.sendVolume(seat); };
      preview.onclick = async () => { await this.listen(); this.preview(seat); };
      return seat;
    });
    this.root.replaceChildren(...this.seats.map((s) => s.root));
    this.show(state);
    this.sound(this.on);
  }

  // Stan z serwera; pudelka, ktorym ktos tu wlasnie rusza suwakiem, nie ruszamy.
  show(state) {
    state.forEach(({ instrument, volume }, i) => {
      const seat = this.seats[i];
      if (seat.unsaved) return;
      seat.select.value = instrument;
      seat.slider.value = volume;
      this.setVolume(seat);
    });
  }

  setVolume(seat) {
    const volume = Number(seat.slider.value);
    seat.value.textContent = volume ? `${volume}%` : "cisza";
    seat.out?.gain.setTargetAtTime(gainOf(volume), this.context.currentTime, 0.03);
  }

  async send(seat, change) {
    seat.unsaved += 1;
    await this.command("/api/orchestra", { box: seat.name, ...change });
    seat.unsaved -= 1;
  }

  // Suwak wysyla najwyzej kilka wartosci na sekunde, a ostatnia zawsze.
  sendVolume(seat) {
    if (seat.timer) return;
    seat.unsaved += 1;
    seat.timer = setTimeout(() => {
      seat.timer = null;
      this.send(seat, { volume: Number(seat.slider.value) });
      seat.unsaved -= 1;
    }, SEND_EVERY_MS);
  }

  sound(on) {
    this.on = on;
    this.note.textContent = on
      ? "Kontrole są na początku wyciszone. Podgłośnij je, żeby porównać z żywą grzybnią."
      : "Dźwięk jest teraz wyłączony. Włączysz go u góry albo przyciskiem ▶.";
  }

  // -------------------------------------------------------------- dzwiek ---
  connect(context, out) {
    this.context = context;
    this.vibrato = context.createOscillator();
    this.vibrato.frequency.value = VIBRATO_HZ;
    this.vibrato.start();
    this.waves = new Map();
    for (const seat of this.seats) {
      seat.out = context.createGain();
      seat.out.gain.value = gainOf(Number(seat.slider.value));
      seat.out.connect(out);
    }
  }

  preview(seat) {
    if (this.recording()) return; // mikrofon nagrywa gitare, a nie podglad
    const { low } = this.sounds.get(seat.select.value);
    const start = this.context.currentTime + 0.05;
    const box = this.seats.indexOf(seat);
    // wyciszone pudelko tez mozna sprawdzic, dlatego podglad omija suwak
    const direct = Number(seat.slider.value) ? seat.out : this.previewOut();
    [12, 15, 19, 24].forEach((step, i) =>
      this.play(box, start + i * 0.3, 0.45, low + step, 90, direct));
  }

  previewOut() {
    if (!this.quiet) {
      this.quiet = this.context.createGain();
      this.quiet.gain.value = gainOf(60);
      this.quiet.connect(this.context.destination);
    }
    return this.quiet;
  }

  play(box, at, duration, midi, velocity, out = this.seats[box].out) {
    const seat = this.seats[box];
    const sound = this.sounds.get(seat.select.value);
    this.light(seat, at, duration, out);
    const frequency = 440 * 2 ** ((midi - 69) / 12);
    const peak = (velocity / 127) * VOLUME * sound.level;
    if (sound.struck) this.strike(sound, at, frequency, peak, out);
    else this.sustain(sound, at, duration, frequency, peak, out);
  }

  // Struna i sztabka: kazda skladowa gasnie osobno, wyzsze szybciej.
  strike(sound, at, frequency, peak, out) {
    for (const [ratio, amount] of sound.partials) {
      if (ratio * frequency > this.context.sampleRate / 2) continue;
      const gain = this.context.createGain();
      gain.connect(out);
      gain.gain.setValueAtTime(0, at);
      gain.gain.linearRampToValueAtTime(peak * amount, at + sound.attack);
      gain.gain.setTargetAtTime(0, at + sound.attack, sound.ring / Math.sqrt(ratio));
      const osc = this.context.createOscillator();
      osc.frequency.value = ratio * frequency;
      this.run(osc, gain, at, at + 5 * sound.ring);
    }
  }

  // Smyczek, dech i organy: brzmi, poki trwa nuta, a potem wybrzmiewa.
  sustain(sound, at, duration, frequency, peak, out) {
    const gain = this.context.createGain();
    gain.connect(out);
    const end = at + duration;
    gain.gain.setValueAtTime(0, at);
    gain.gain.linearRampToValueAtTime(peak, at + Math.min(sound.attack, duration / 3));
    gain.gain.setTargetAtTime(0, end, sound.ring / 3);
    const spread = sound.detune ? [-sound.detune, sound.detune] : [0];
    for (const cents of spread) {
      const osc = this.context.createOscillator();
      osc.setPeriodicWave(this.wave(sound, spread.length));
      osc.frequency.value = frequency;
      osc.detune.value = cents;
      let depth = null;
      if (sound.vibrato) {
        depth = this.context.createGain();
        depth.gain.value = sound.vibrato;
        this.vibrato.connect(depth).connect(osc.detune);
      }
      this.run(osc, gain, at, end + 2 * sound.ring, depth);
    }
  }

  run(osc, gain, from, to, depth = null) {
    osc.connect(gain);
    osc.start(from);
    osc.stop(to);
    osc.onended = () => {
      gain.disconnect();
      if (depth) this.vibrato.disconnect(depth);
    };
  }

  wave(sound, voices) {
    if (!this.waves.has(sound.id)) {
      const size = 1 + Math.max(...sound.partials.map(([ratio]) => ratio));
      const sine = new Float32Array(size);
      for (const [ratio, amount] of sound.partials) sine[ratio] = amount / Math.sqrt(voices);
      this.waves.set(sound.id, this.context.createPeriodicWave(
        new Float32Array(size), sine, { disableNormalization: true }));
    }
    return this.waves.get(sound.id);
  }

  // Lampka przy pudelku, ktore wlasnie slychac.
  light(seat, at, duration, out) {
    const wait = (at - this.context.currentTime) * 1000;
    setTimeout(() => {
      if (!this.on || (out === seat.out && Number(seat.slider.value) === 0)) return;
      seat.root.classList.add("sounds");
      clearTimeout(seat.dark);
      seat.dark = setTimeout(() => seat.root.classList.remove("sounds"), Math.min(duration, 0.6) * 1000);
    }, Math.max(0, wait));
  }
}
