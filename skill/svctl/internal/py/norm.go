package py

import "golang.org/x/text/unicode/norm"

// NFKC and NFD are unicodedata.normalize.
func NFKC(s string) string { return norm.NFKC.String(s) }
func NFD(s string) string  { return norm.NFD.String(s) }
