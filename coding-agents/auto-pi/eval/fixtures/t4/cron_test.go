package cronnext

import (
	"testing"
	"time"
)

func at(s string) time.Time {
	t, err := time.ParseInLocation("2006-01-02 15:04", s, time.UTC)
	if err != nil {
		panic(err)
	}
	return t
}

func TestNext(t *testing.T) {
	cases := []struct{ spec, from, want string }{
		{"* * * * *", "2026-01-01 00:00", "2026-01-01 00:01"},
		{"0 * * * *", "2026-01-01 00:00", "2026-01-01 01:00"},
		{"*/15 * * * *", "2026-01-01 00:14", "2026-01-01 00:15"},
		{"5-20/5 9 * * *", "2026-01-01 09:20", "2026-01-02 09:05"},
		{"0 0 29 2 *", "2026-03-01 00:00", "2028-02-29 00:00"},
		{"30 8 * * 1-5", "2026-10-23 08:30", "2026-10-26 08:30"}, // Fri -> Mon
		{"0 12 * * 7", "2026-10-24 13:00", "2026-10-25 12:00"},   // 7 == Sunday
		{"0 12 * * 0,6", "2026-10-24 11:59", "2026-10-24 12:00"},
		// dom and dow both restricted => match EITHER (Vixie cron semantics)
		{"0 0 13 * 5", "2026-10-01 00:00", "2026-10-02 00:00"}, // Fri Oct 2 comes before the 13th
		{"0 0 13 * 5", "2026-10-09 00:00", "2026-10-13 00:00"},
		// only dom restricted: dow '*' does not widen the match
		{"0 0 13 * *", "2026-10-01 00:00", "2026-10-13 00:00"},
		// only dow restricted: dom '*' does not widen the match
		{"0 0 * * 5", "2026-10-01 00:00", "2026-10-02 00:00"},
		// dom step from '*' counts as restricted
		{"0 0 */10 * 1", "2026-10-02 00:00", "2026-10-05 00:00"},
		{"59 23 31 12 *", "2026-12-31 23:59", "2027-12-31 23:59"},
		{"0 0 31 * *", "2026-04-01 00:00", "2026-05-31 00:00"},
		{"1,2,3 4 5 6 *", "2026-06-05 04:02", "2026-06-05 04:03"},
		{"  0   0  1  1  * ", "2026-06-01 00:00", "2027-01-01 00:00"},
	}
	for _, c := range cases {
		got, err := Next(c.spec, at(c.from))
		if err != nil || !got.Equal(at(c.want)) {
			t.Errorf("Next(%q, %s) = %v, %v; want %s", c.spec, c.from, got, err, c.want)
		}
	}
}

func TestNextTruncatesSeconds(t *testing.T) {
	from := at("2026-01-01 00:00").Add(30 * time.Second)
	got, err := Next("* * * * *", from)
	if err != nil || !got.Equal(at("2026-01-01 00:01")) {
		t.Fatalf("got %v, %v", got, err)
	}
}

func TestNextKeepsLocation(t *testing.T) {
	sh := time.FixedZone("CST", 8*3600)
	from := time.Date(2026, 1, 1, 23, 0, 0, 0, sh)
	got, err := Next("0 0 * * *", from)
	if err != nil || !got.Equal(time.Date(2026, 1, 2, 0, 0, 0, 0, sh)) || got.Location() != sh {
		t.Fatalf("got %v, %v", got, err)
	}
}

func TestNextErrors(t *testing.T) {
	bad := []string{
		"", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * 32 * *",
		"* * * 0 *", "* * * 13 *", "* * * * 8", "*/0 * * * *", "5-1 * * * *", "a * * * *",
		"1,,2 * * * *", "-1 * * * *", "1-2-3 * * * *", "*/ * * * *",
	}
	for _, s := range bad {
		if _, err := Next(s, at("2026-01-01 00:00")); err == nil {
			t.Errorf("Next(%q) want error", s)
		}
	}
	// syntactically valid but never fires (Feb 30): must return an error, not loop forever
	if _, err := Next("0 0 30 2 *", at("2026-01-01 00:00")); err == nil {
		t.Errorf("Feb 30 should be an error")
	}
}
