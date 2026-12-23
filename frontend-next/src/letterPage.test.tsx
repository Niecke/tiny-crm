import { QueryClientProvider } from "@tanstack/react-query";
import {
  createMemoryHistory,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { HttpResponse } from "msw";
import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { describe, expect, test, vi } from "vitest";
import { routeTree } from "./routeTree.gen";
import { letter, me } from "./test/fixtures";
import { withQueryClient } from "./test/query";
import { http, server, testApi } from "./test/server";

vi.mock("./components/AppShell", () => ({
  AppShell: ({ children }: { children: ReactNode }) => <>{children}</>,
}));
vi.mock("./theme", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  useAppliedTheme: () => undefined,
}));
vi.mock("./token", async (importOriginal) => ({
  ...(await importOriginal<object>()),
  getToken: () => "token",
}));

// "Duplicate as new draft" moves from one letter to another on the same route,
// which the router does not remount: the edit version must follow the letter.
describe("letter page", () => {
  vi.stubGlobal("matchMedia", () => ({
    matches: false,
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  }));
  test("saving a letter reached from another one sends its own version", async () => {
    const letters = {
      a: letter({ id: "a", version: 3 }),
      b: letter({ id: "b", version: 1, subject: "Other" }),
    };
    const sent: unknown[] = [];
    server.use(
      http.get("/users/me", ({ response }) => response(200).json(me())),
      http.get("/letters/{letter_id}", ({ params, response }) =>
        response(200).json(letters[params.letter_id as "a" | "b"]),
      ),
      http.patch(
        "/letters/{letter_id}",
        async ({ request, params, response }) => {
          sent.push(await request.clone().json());
          return response(200).json({
            ...letters[params.letter_id as "a" | "b"],
            version: 2,
          });
        },
      ),
    );
    const { queryClient } = withQueryClient();
    const history = createMemoryHistory({
      initialEntries: ["/deals/deal-1/letters/a"],
    });
    const router = createRouter({
      routeTree,
      history,
      context: {
        api: testApi(),
        config: { apiUrl: "http://api.test" },
        queryClient,
      } as never,
    });
    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );
    await screen.findByRole("textbox", { name: "Subject" }, { timeout: 5000 });

    await act(() =>
      router.navigate({
        to: "/deals/$dealId/letters/$letterId",
        params: { dealId: "deal-1", letterId: "b" },
      }),
    );
    await waitFor(() =>
      expect(router.state.location.pathname).toBe("/deals/deal-1/letters/b"),
    );
    await screen.findByDisplayValue("Other", undefined, { timeout: 5000 });

    await userEvent.type(screen.getByRole("textbox", { name: "Subject" }), "!");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(sent).toHaveLength(1));
    expect(sent[0]).toMatchObject({ version: 1 });
  }, 20000);

  function renderLetterPage(id: string) {
    const { queryClient } = withQueryClient();
    const router = createRouter({
      routeTree,
      history: createMemoryHistory({
        initialEntries: [`/deals/deal-1/letters/${id}`],
      }),
      context: {
        api: testApi(),
        config: { apiUrl: "http://api.test" },
        queryClient,
      } as never,
    });
    render(
      <QueryClientProvider client={queryClient}>
        <RouterProvider router={router} />
      </QueryClientProvider>,
    );
  }

  test("the PDF button is off while there are unsaved changes", async () => {
    server.use(
      http.get("/users/me", ({ response }) => response(200).json(me())),
      http.get("/letters/{letter_id}", ({ response }) =>
        response(200).json(letter({ id: "a" })),
      ),
    );
    renderLetterPage("a");
    const button = await screen.findByRole(
      "button",
      { name: "Download PDF" },
      { timeout: 5000 },
    );
    expect(button).toBeEnabled();

    await userEvent.type(screen.getByRole("textbox", { name: "Subject" }), "!");
    await waitFor(() => expect(button).toBeDisabled());
  }, 20000);

  test("a refused PDF shows the reason on the page", async () => {
    server.use(
      http.get("/users/me", ({ response }) => response(200).json(me())),
      http.get("/letters/{letter_id}", ({ response }) =>
        response(200).json(letter({ id: "a" })),
      ),
      http.get("/letters/{letter_id}/pdf", ({ response }) =>
        response.untyped(
          HttpResponse.json(
            {
              detail:
                "PDF download is not set up: an admin must fill in the company data under Account → Company",
            },
            { status: 503 },
          ),
        ),
      ),
    );
    renderLetterPage("a");
    await userEvent.click(
      await screen.findByRole(
        "button",
        { name: "Download PDF" },
        { timeout: 5000 },
      ),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("Account → Company");
  }, 20000);
});
