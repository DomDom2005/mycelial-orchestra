// Film z koncertu: guzik, postep i gotowy plik. Film robi program (film.py),
// tu jest tylko to, co widac.

const HINT = "Świecąca grzybnia i jej muzyka w jednym pliku, do pokazania znajomym. " +
  "Program sam wybiera najmocniejsze odpowiedzi.";

export function filmSection({ $, key, command, inApp, onPlay }) {
  const local = ["127.0.0.1", "localhost"].includes(location.hostname);
  const video = $("film-video");
  let loaded = "";
  video.onplay = onPlay; // dwie muzyki naraz to halas

  const say = (text) => { $("film-note").textContent = text; };
  $("film-make").onclick = () => command("/api/film", {}, say);
  $("film-show").onclick = () => command("/api/film/show", {}, say);

  function show(film, finished) {
    $("film").hidden = !film || (finished && !inApp && film.status !== "done");
    if (!film) return;
    const working = film.status === "working";
    const done = film.status === "done";
    $("film-progress").hidden = !working;
    if (working && film.part != null) $("film-progress").value = film.part;
    else $("film-progress").removeAttribute("value");

    // Po zakonczeniu pomiaru serwer dziala dalej tylko we wlasnym oknie programu.
    // W przegladarce zostaje wtedy sam napis, gdzie lezy plik.
    const offline = finished && !inApp;
    $("film-make").hidden = working || offline;
    $("film-make").disabled = !film.ready;
    $("film-make").textContent = done ? "Zrób nowy film" : "Zrób film";
    $("film-show").hidden = !done || !local || offline;
    $("film-save").hidden = !done || offline;
    video.hidden = !done || offline;
    if (done && loaded !== film.name) {
      loaded = film.name;
      const address = `/film.mp4?k=${encodeURIComponent(key)}&f=${encodeURIComponent(film.name)}`;
      video.src = address;
      $("film-save").href = address;
      $("film-save").download = film.name;
    }
    if (video.hidden && !video.paused) video.pause();

    if (working) say(film.text);
    else if (done) say(`Gotowe: ${film.seconds} s. Plik ${film.name} leży obok nagranej sesji.`);
    else if (film.status === "error") say(`Nie udało się: ${film.text}`);
    else say(film.ready ? HINT : `${HINT} Guzik zadziała, gdy grzybnia odpowie na pierwszy rytm.`);
  }

  return { show };
}
