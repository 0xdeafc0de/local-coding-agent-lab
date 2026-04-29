CC ?= cc
CFLAGS ?= -Wall -Wextra -Werror

.PHONY: all test clean

all: main

main: main.c
	$(CC) $(CFLAGS) -o main main.c

test: main
	./main >/dev/null

clean:
	rm -f main
