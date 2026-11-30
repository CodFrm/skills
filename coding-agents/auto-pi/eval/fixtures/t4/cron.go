package cronnext

import "time"

// Next returns the earliest time strictly after `from` (truncated to the minute) that matches the
// 5-field cron spec "minute hour day-of-month month day-of-week", in from's location.
// See cron_test.go for the exact contract.
func Next(spec string, from time.Time) (time.Time, error) {
	panic("TODO")
}
