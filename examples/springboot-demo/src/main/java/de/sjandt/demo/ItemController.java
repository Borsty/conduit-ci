package de.sjandt.demo;

import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicLong;

import org.springframework.beans.factory.annotation.Value;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

/** Dummy-API zum Vorführen der Pipeline: Version und eine kleine In-Memory-Liste. */
@RestController
@RequestMapping("/api")
public class ItemController {

    public record Item(long id, String name) {}

    private final Map<Long, Item> items = new ConcurrentHashMap<>();
    private final AtomicLong ids = new AtomicLong();
    private final String version;

    public ItemController(@Value("${app.version:dev}") String version) {
        this.version = version;
    }

    @GetMapping("/version")
    public Map<String, String> version() {
        return Map.of("app", "demo-service", "version", version);
    }

    @GetMapping("/items")
    public List<Item> list() {
        return items.values().stream().sorted((a, b) -> Long.compare(a.id(), b.id())).toList();
    }

    @PostMapping("/items")
    public ResponseEntity<Item> create(@RequestBody Map<String, String> body) {
        String name = body.get("name");
        if (name == null || name.isBlank()) {
            return ResponseEntity.badRequest().build();
        }
        Item item = new Item(ids.incrementAndGet(), name.strip());
        items.put(item.id(), item);
        return ResponseEntity.status(HttpStatus.CREATED).body(item);
    }

    @GetMapping("/items/{id}")
    public ResponseEntity<Item> get(@PathVariable long id) {
        Item item = items.get(id);
        return item == null ? ResponseEntity.notFound().build() : ResponseEntity.ok(item);
    }
}
