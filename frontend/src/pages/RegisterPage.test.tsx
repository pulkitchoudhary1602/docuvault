import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { expect, it, vi } from "vitest";
import { AuthProvider } from "../auth/AuthContext";
import RegisterPage from "./RegisterPage";

const fetchMock = vi.fn<typeof fetch>();

/** The answers of the server: whether a code is required, and the result of registering. */
function open(info: Response, registerStatus = 500) {
  fetchMock.mockReset().mockImplementation(async (input) => {
    if (input === "/api/auth/registration") return info;
    const detail = registerStatus === 403 ? "Invalid invite code" : "Broken";
    return new Response(JSON.stringify({ detail }), { status: registerStatus });
  });
  vi.stubGlobal("fetch", fetchMock);
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <AuthProvider>
        <MemoryRouter initialEntries={["/register"]}>
          <RegisterPage />
        </MemoryRouter>
      </AuthProvider>
    </QueryClientProvider>,
  );
}

const infoResponse = (required: boolean) =>
  new Response(JSON.stringify({ invite_code_required: required }));

async function submit() {
  await userEvent.click(screen.getByRole("button", { name: "Create account" }));
}

async function fillIn() {
  await userEvent.type(screen.getByLabelText("Email"), "me@example.com");
  await userEvent.type(screen.getByLabelText("Password"), "long-enough");
}

function sentBody(): unknown {
  const call = fetchMock.mock.calls.find(
    ([url]) => url === "/api/auth/register",
  );
  return call && JSON.parse(String(call[1]?.body));
}

it("does not ask for an invite code if none is needed", async () => {
  open(infoResponse(false));
  await fillIn();
  await submit();

  await waitFor(() =>
    expect(sentBody()).toEqual({
      email: "me@example.com",
      password: "long-enough",
    }),
  );
  expect(screen.queryByLabelText("Invite code")).toBeNull();
});

it("asks for the invite code and sends it", async () => {
  open(infoResponse(true));
  const field = await screen.findByLabelText("Invite code");
  await fillIn();
  await submit();
  expect(field).toHaveAccessibleDescription("Enter your invite code.");
  expect(field).toHaveFocus();
  expect(sentBody()).toBeUndefined();

  await userEvent.type(field, " abc ");
  await submit();
  await waitFor(() => expect(sentBody()).toMatchObject({ invite_code: "abc" }));
});

it("shows the field when the server demands a code after all", async () => {
  open(new Response("", { status: 500 }), 403);
  await fillIn();
  await submit();

  const field = await screen.findByLabelText("Invite code");
  expect(field).toHaveAccessibleDescription("Invalid invite code");
});
