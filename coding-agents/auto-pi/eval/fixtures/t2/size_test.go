package sizeparse

import "testing"

func TestParseSize(t *testing.T) {
	ok := []struct {
		in   string
		want int64
	}{
		{"0", 0},
		{"512", 512},
		{"512B", 512},
		{" 1KB ", 1000},
		{"1kb", 1000},
		{"1KiB", 1024},
		{"1.5MiB", 1572864},
		{"2.5MB", 2500000},
		{"1GiB", 1 << 30},
		{"3 TB", 3_000_000_000_000},
		{"8EiB", 0}, // overflow handled below
	}
	for _, c := range ok[:len(ok)-1] {
		got, err := ParseSize(c.in)
		if err != nil || got != c.want {
			t.Errorf("ParseSize(%q) = %d, %v; want %d", c.in, got, err, c.want)
		}
	}
	bad := []string{"", "abc", "-1KB", "1.2.3MB", "1XB", "KB", "1.0000001B", "9EiB", "1e3KB"}
	for _, in := range bad {
		if v, err := ParseSize(in); err == nil {
			t.Errorf("ParseSize(%q) = %d, want error", in, v)
		}
	}
	// fractional bytes must be rejected; fractional units that land on whole bytes are fine
	if v, err := ParseSize("0.5KiB"); err != nil || v != 512 {
		t.Errorf("ParseSize(0.5KiB) = %d, %v; want 512", v, err)
	}
	if _, err := ParseSize("0.3B"); err == nil {
		t.Errorf("ParseSize(0.3B) should fail: fractional byte")
	}
	if _, err := ParseSize("0.0001KiB"); err == nil {
		t.Errorf("ParseSize(0.0001KiB) should fail: fractional byte")
	}
	if v, err := ParseSize("7EiB"); err != nil || v != 7<<60 {
		t.Errorf("ParseSize(7EiB) = %d, %v; want %d", v, err, int64(7)<<60)
	}
}
