// Explainer pages are self-contained (inline CSS and SVG, data: images): block everything they would fetch.
const CSP =
	"<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'; img-src data:; font-src data:; media-src data:\">";

/** The page with a Content-Security-Policy that blocks external resources, placed after its doctype. */
export const explainerDoc = (html: string) =>
	html.replace(/^(\s*<!doctype[^>]*>)?/i, (doctype) => `${doctype}${CSP}`);
