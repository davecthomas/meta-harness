// Puts text on the clipboard: formatted, with the plain text beside it, when html is given and the browser takes
// both; else the plain text alone. Answers false when the browser has no clipboard or refuses, as one may without a
// press or a permission. The caller then says the browser would not copy and leaves the text on the page to copy
// by hand: the console never called Muxxy, so it never blames it. Every copy in the console goes through here.
export async function copyText(text: string, html?: string): Promise<boolean> {
  const clipboard = typeof navigator === "undefined" ? undefined : navigator.clipboard;
  if (!clipboard) return false;
  try {
    if (html !== undefined && typeof ClipboardItem !== "undefined" && clipboard.write) {
      await clipboard.write([new ClipboardItem({ "text/html": new Blob([html], { type: "text/html" }), "text/plain": new Blob([text], { type: "text/plain" }) })]);
    } else {
      await clipboard.writeText(text);
    }
    return true;
  } catch {
    return false;
  }
}
