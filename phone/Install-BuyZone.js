// Variables used by Scriptable.
// These must be at the very top of the file. Do not edit.
// icon-color: deep-green; icon-glyph: download;
// Install BuyZone: paste into a new Scriptable script and run it once. No token needed (public repo).
const OWNER = "EncodedOsprey", REPO = "BuyZone", BRANCH = "main";
const SRC = `https://raw.githubusercontent.com/${OWNER}/${REPO}/${BRANCH}/phone/BuyZone.js`;
const req = new Request(SRC);
req.timeoutInterval = 30;
let code = "", status = 0;
try { code = await req.loadString(); status = req.response.statusCode; } catch (e) { code = String(e); }
const done = new Alert();
if (status === 200 && code.includes("async function main")) {
  const norm = (p) => p.replace(/^\/private(?=\/)/, ""), dir = module.filename.slice(0, module.filename.lastIndexOf("/"));
  let fm = FileManager.local(); // same documents folder as this script: iCloud Drive if it lives there
  try { const ic = FileManager.iCloud(); if (norm(dir).startsWith(norm(ic.documentsDirectory()))) fm = ic; } catch (e) {}
  fm.writeString(fm.joinPath(dir, "BuyZone.js"), code);
  done.title = "Installed ✓";
  done.message = "Installed — now run BuyZone and add the widget.";
} else {
  done.title = "Install failed";
  done.message = status === 404
    ? `${OWNER}/${REPO} looks private (HTTP 404). Make it public at https://github.com/${OWNER}/${REPO}/settings (Danger Zone → Change visibility), then run this again.`
    : `Couldn't download BuyZone.js (${status === 200 ? "unexpected content" : status ? "HTTP " + status : code}). Check your connection and try again.`;
}
done.addAction("OK");
await done.present();
Script.complete();
