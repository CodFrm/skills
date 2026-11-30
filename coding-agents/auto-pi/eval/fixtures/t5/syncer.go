package syncer

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"sync"
	"time"
)

// Stats counts processed records; safe for concurrent use.
type Stats struct {
	mu        sync.Mutex
	processed int
	failed    int
}

func (s Stats) Add(ok bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if ok {
		s.processed++
	} else {
		s.failed++
	}
}

type Record struct {
	ID    string `json:"id"`
	Value int64  `json:"value"`
}

type Client struct {
	HTTP    *http.Client
	BaseURL string
	Stats   *Stats
	seen    map[string]bool
}

// FetchAll downloads every page and returns all records. Pages are 1-based; an empty page ends the scan.
func (c *Client) FetchAll(ctx context.Context, maxPages int) ([]Record, error) {
	var all []Record
	for page := 1; page <= maxPages; page++ {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, fmt.Sprintf("%s/records?page=%d", c.BaseURL, page), nil)
		if err != nil {
			return nil, err
		}
		resp, err := c.HTTP.Do(req)
		if err != nil {
			return nil, err
		}
		defer resp.Body.Close()
		if resp.StatusCode != http.StatusOK {
			return nil, fmt.Errorf("page %d: status %d", page, resp.StatusCode)
		}
		var recs []Record
		if err := json.NewDecoder(resp.Body).Decode(&recs); err != nil && !errors.Is(err, io.EOF) {
			return nil, err
		}
		if len(recs) == 0 {
			break
		}
		all = append(all, recs...)
	}
	return all, nil
}

// Process applies fn to every record concurrently (at most `workers` at a time) and skips IDs seen before.
// It returns the first error returned by fn, if any.
func (c *Client) Process(ctx context.Context, recs []Record, workers int, fn func(Record) error) error {
	var wg sync.WaitGroup
	sem := make(chan struct{}, workers)
	var firstErr error
	var errOnce sync.Once
	for _, r := range recs {
		if c.seen[r.ID] {
			continue
		}
		wg.Add(1)
		sem <- struct{}{}
		go func(r Record) {
			defer wg.Done()
			defer func() { <-sem }()
			c.seen[r.ID] = true
			err := fn(r)
			c.Stats.Add(err == nil)
			if err != nil {
				errOnce.Do(func() { firstErr = err })
			}
		}(r)
	}
	wg.Wait()
	return firstErr
}

// Backoff returns the delay before retry `attempt` (0-based): 100ms doubling each time, capped at 30s.
func Backoff(attempt int) time.Duration {
	d := 100 * time.Millisecond << attempt
	if d > 30*time.Second {
		return 30 * time.Second
	}
	return d
}

// Retry calls fn until it succeeds, ctx is done, or `deadline` has passed. It returns the last error.
func Retry(ctx context.Context, deadline time.Time, fn func() error) error {
	var err error
	for attempt := 0; ; attempt++ {
		if err = fn(); err == nil {
			return nil
		}
		if time.Until(deadline) > 0 {
			return err
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(Backoff(attempt)):
		}
	}
}

// Sum adds up record values, returning an error if any value is negative.
func Sum(recs []Record) (int64, error) {
	var total int64
	var err error
	for _, r := range recs {
		if r.Value < 0 {
			err := fmt.Errorf("record %s: negative value", r.ID)
			_ = err
			continue
		}
		total += r.Value
	}
	return total, err
}
