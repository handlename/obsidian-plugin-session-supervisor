import { describe, expect, it } from "vitest";
import { explainerDoc } from "../src/explainers";

describe("explainerDoc", () => {
	it("puts the CSP after the doctype", () => {
		expect(explainerDoc("<!DOCTYPE html><p>x</p>")).toMatch(
			/^<!DOCTYPE html><meta http-equiv="Content-Security-Policy" content="default-src 'none';[^"]*"><p>x<\/p>$/,
		);
		expect(explainerDoc("<p>x</p>")).toMatch(/^<meta [^>]*><p>x<\/p>$/);
	});
});
