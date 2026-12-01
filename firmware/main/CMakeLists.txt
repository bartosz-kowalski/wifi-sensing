idf_component_register(
    SRCS
        "main.c"
    INCLUDE_DIRS
        "."
    REQUIRES
        log esp_netif esp_wifi sense host node report sniff
)
