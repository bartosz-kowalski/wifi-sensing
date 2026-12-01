idf_component_register(SRCS "node.c"
                    INCLUDE_DIRS "."
                    REQIRES node esp_wifi esp_netif esp_event nvs_flash)