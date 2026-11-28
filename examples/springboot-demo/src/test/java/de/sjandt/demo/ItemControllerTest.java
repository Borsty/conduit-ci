package de.sjandt.demo;

import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.*;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.*;

import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.WebMvcTest;
import org.springframework.http.MediaType;
import org.springframework.test.web.servlet.MockMvc;

@WebMvcTest(ItemController.class)
class ItemControllerTest {

    @Autowired
    MockMvc mvc;

    @Test
    void versionIsReported() throws Exception {
        mvc.perform(get("/api/version")).andExpect(status().isOk()).andExpect(jsonPath("$.app").value("demo-service"));
    }

    @Test
    void createdItemCanBeFetched() throws Exception {
        mvc.perform(post("/api/items").contentType(MediaType.APPLICATION_JSON).content("{\"name\":\"Bread\"}"))
                .andExpect(status().isCreated()).andExpect(jsonPath("$.name").value("Bread"));
        mvc.perform(get("/api/items/1")).andExpect(status().isOk()).andExpect(jsonPath("$.name").value("Bread"));
    }

    @Test
    void blankNameIsRejected() throws Exception {
        mvc.perform(post("/api/items").contentType(MediaType.APPLICATION_JSON).content("{\"name\":\" \"}"))
                .andExpect(status().isBadRequest());
    }
}
