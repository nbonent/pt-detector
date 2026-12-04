CC ?= gcc
PKG_CONFIG ?= pkg-config

RKNN_API_DIR ?= /usr/include
RKNN_LIB_DIR ?= $(HOME)/lib
GST_PLUGIN_DIR ?= $(HOME)/.local/lib/gstreamer-1.0
TARGET := build/libgstptpeople.so
SOURCE := ptpeople.c

CPPFLAGS += -I$(RKNN_API_DIR) -DPACKAGE=\"pt-detector\" -DPACKAGE_VERSION=\"1.0.0\"
CFLAGS += -O3 -std=c11 -fPIC -Wall -Wextra -Wformat=2
CFLAGS += $(shell $(PKG_CONFIG) --cflags gstreamer-video-1.0)
LDLIBS += $(shell $(PKG_CONFIG) --libs gstreamer-video-1.0)
LDLIBS += -L$(RKNN_LIB_DIR) -lrknnrt -lm
LDFLAGS += -shared -Wl,-z,defs

.PHONY: all install clean

all: $(TARGET)

$(TARGET): $(SOURCE)
	mkdir -p build
	$(CC) $(CPPFLAGS) $(CFLAGS) $(LDFLAGS) -o $@ $< $(LDLIBS)

install: $(TARGET)
	mkdir -p "$(GST_PLUGIN_DIR)"
	install -m 0755 $(TARGET) "$(GST_PLUGIN_DIR)/libgstptpeople.so"
	@echo "Installed $(GST_PLUGIN_DIR)/libgstptpeople.so"

clean:
	rm -rf build
