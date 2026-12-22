// Answers that a complex's records filled in, so that another home doesn't keep them.
// Taking them back clears only what is still as it was filled: an answer the household changed by hand stays.
export const createFills = (read, write) => {
  const given = new Map(); // question → the value filled in
  return {
    fill(answers) {
      for (const [name, value] of Object.entries(answers)) {
        if (!value) continue;
        write(name, value);
        given.set(name, value);
      }
    },
    takeBack() {
      for (const [name, value] of given) if (read(name) === value) write(name, "");
      given.clear();
    },
  };
};
