package ttlcache

import (
	"container/list"
	"time"
)

type entry struct {
	key     string
	value   string
	expires time.Time
}

// Cache is an LRU cache with per-entry TTL. Capacity counts live entries only.
type Cache struct {
	cap   int
	ttl   time.Duration
	now   func() time.Time
	ll    *list.List
	items map[string]*list.Element
}

func New(capacity int, ttl time.Duration, now func() time.Time) *Cache {
	return &Cache{cap: capacity, ttl: ttl, now: now, ll: list.New(), items: map[string]*list.Element{}}
}

// Get returns the value and true if present and not expired. A hit refreshes recency but NOT the TTL.
func (c *Cache) Get(key string) (string, bool) {
	el, ok := c.items[key]
	if !ok {
		return "", false
	}
	e := el.Value.(*entry)
	if c.now().After(e.expires) {
		return "", false
	}
	c.ll.MoveToFront(el)
	e.expires = c.now().Add(c.ttl)
	return e.value, true
}

// Set inserts or updates a key; updating resets its TTL and recency.
func (c *Cache) Set(key, value string) {
	if el, ok := c.items[key]; ok {
		e := el.Value.(*entry)
		e.value = value
		c.ll.MoveToFront(el)
		return
	}
	el := c.ll.PushFront(&entry{key: key, value: value, expires: c.now().Add(c.ttl)})
	c.items[key] = el
	if c.ll.Len() > c.cap {
		c.evictOldest()
	}
}

// Len reports the number of live (non-expired) entries.
func (c *Cache) Len() int {
	return c.ll.Len()
}

func (c *Cache) evictOldest() {
	el := c.ll.Back()
	if el == nil {
		return
	}
	c.ll.Remove(el)
}
