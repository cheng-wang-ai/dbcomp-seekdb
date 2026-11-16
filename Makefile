CXX ?= g++
CXXFLAGS ?= -std=c++17 -O3 -DNDEBUG -Wall -Wextra -Wpedantic
CPPFLAGS ?= -Isrc
# Separate from CXXFLAGS so command-line/environment CXXFLAGS cannot drop the
# exact-arithmetic flags.  They are appended to both compile and link commands.
FPFLAGS := -ffp-contract=off -fno-fast-math -fexcess-precision=standard
THREADFLAGS := -pthread
LDFLAGS ?=
LDLIBS ?=

ifdef STATIC
CXXFLAGS += -static
endif

BUILD_DIR := build
TARGET := $(BUILD_DIR)/minivectordb
SOURCES := $(wildcard src/*.cpp)
OBJECTS := $(patsubst src/%.cpp,$(BUILD_DIR)/%.o,$(SOURCES))
DEPS := $(OBJECTS:.o=.d)

.PHONY: all clean test

all: $(TARGET)

$(TARGET): $(OBJECTS)
	$(CXX) $(CXXFLAGS) $(FPFLAGS) $(THREADFLAGS) $(LDFLAGS) -o $@ $(OBJECTS) $(LDLIBS)

$(BUILD_DIR)/%.o: src/%.cpp | $(BUILD_DIR)
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(FPFLAGS) $(THREADFLAGS) -MMD -MP -c $< -o $@

$(BUILD_DIR):
	mkdir -p $@

clean:
	rm -rf $(BUILD_DIR)

test: $(TARGET)
	python3 tests/run_tests.py --binary $(TARGET)

-include $(DEPS)
