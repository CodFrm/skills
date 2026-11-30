package ttlcache

import (
	"testing"
	"time"
)

type clock struct{ t time.Time }

func (c *clock) now() time.Time      { return c.t }
func (c *clock) add(d time.Duration) { c.t = c.t.Add(d) }

func TestLRUEviction(t *testing.T) {
	ck := &clock{t: time.Unix(0, 0)}
	c := New(2, time.Minute, ck.now)
	c.Set("a", "1")
	c.Set("b", "2")
	c.Get("a")
	c.Set("c", "3") // evicts b
	if _, ok := c.Get("b"); ok {
		t.Fatal("b should be evicted")
	}
	if v, ok := c.Get("a"); !ok || v != "1" {
		t.Fatal("a should survive")
	}
	if c.Len() != 2 {
		t.Fatalf("len=%d want 2", c.Len())
	}
	c.Set("b", "again") // re-adding an evicted key must work and evict the LRU (c)
	if _, ok := c.Get("c"); ok {
		t.Fatal("c should be evicted")
	}
	if v, ok := c.Get("b"); !ok || v != "again" {
		t.Fatal("b should be back")
	}
}

func TestTTL(t *testing.T) {
	ck := &clock{t: time.Unix(0, 0)}
	c := New(10, time.Minute, ck.now)
	c.Set("a", "1")
	ck.add(40 * time.Second)
	c.Get("a") // hit must NOT extend TTL
	ck.add(30 * time.Second)
	if _, ok := c.Get("a"); ok {
		t.Fatal("a should have expired at t=60s")
	}
	c.Set("b", "1")
	ck.add(50 * time.Second)
	c.Set("b", "2") // update resets TTL
	ck.add(50 * time.Second)
	if v, ok := c.Get("b"); !ok || v != "2" {
		t.Fatal("b should be alive after update reset its TTL")
	}
	ck.add(time.Minute)
	if c.Len() != 0 {
		t.Fatalf("expired entries must not count: len=%d", c.Len())
	}
}

func TestExpiredDoNotTakeCapacity(t *testing.T) {
	ck := &clock{t: time.Unix(0, 0)}
	c := New(2, time.Minute, ck.now)
	c.Set("old1", "x")
	c.Set("old2", "x")
	ck.add(2 * time.Minute)
	c.Set("a", "1")
	c.Set("b", "2")
	if _, ok := c.Get("a"); !ok {
		t.Fatal("a must not be evicted: expired entries should be dropped first")
	}
	if _, ok := c.Get("b"); !ok {
		t.Fatal("b missing")
	}
}
