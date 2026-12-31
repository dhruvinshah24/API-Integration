import {QueryClient, QueryClientProvider} from "@tanstack/react-query";
import {cleanup, fireEvent, render, screen} from "@testing-library/react";
import {afterEach, expect, it, vi} from "vitest";
import {DeveloperReview} from "../features/planning/DeveloperReview";
import {apiRequest} from "../api/client";

const auth=vi.hoisted(()=>({canWrite:true}));
vi.mock("../auth/AuthContext",()=>({useAuth:()=>auth}));
vi.mock("../api/client",()=>({apiRequest:vi.fn()}));
afterEach(()=>{cleanup();vi.resetAllMocks();auth.canWrite=true;});
const proposal={role:"client",path:"app/Client.php",purpose:"Send",symbol:"Client::send",
  basis:"Suggested",rationale:"Use transport",dependencies:[],checks:["Verify"],requirements:["REQ"]};
const question={key:"Q1",original:"Which fields?",why:"Missing fields",evidence:["Pinned schema"]};
function open(){
  render(<QueryClientProvider client={new QueryClient()}>
    <DeveloperReview caseId="case" workspace="space" jobId="job" digest="source" proposals={[proposal]}/>
  </QueryClientProvider>);
}
it("sends only developer edits against the design and displays the saved plan without approval",async()=>{
  const request=vi.mocked(apiRequest);
  request.mockResolvedValueOnce({questions:[question],history:[]}).mockResolvedValueOnce({
    revision:1,created:"2026-01-01",developer:"person",components:[],questions:[],
    plan:{version:1,open:["Q1"],order:["client"],sequence:[],trace:[]},
  });
  open();
  const generate=await screen.findByText("Generate reviewed plan");
  expect(generate).toBeDisabled();
  fireEvent.change(screen.getByLabelText("Proposed location"),{target:{value:"app/Api/Client.php"}});
  fireEvent.click(screen.getByText("Confirm component"));
  fireEvent.click(screen.getByText(/Questions · 1 open/));
  fireEvent.click(screen.getByText(/Q1 · unresolved/));
  expect(screen.getByText("Pinned schema")).toBeVisible();
  fireEvent.click(generate);
  expect(await screen.findByText(/Implementation Plan v1 · Review only/)).toBeVisible();
  expect(request).toHaveBeenLastCalledWith("/api/v1/integrations/case/plan-designs/job/reviews",{
    method:"POST",body:{action:"generate",revision:0,digest:"source",components:[
      {path:"app/Api/Client.php",role:"client",decision:"confirmed",responsibility:"Send",comment:""}],
      questions:[{key:"Q1",answer:"",decision:"unresolved",comment:""}]}});
  expect(screen.queryByRole("button",{name:/approve plan/i})).toBeNull();
});
it("does not expose save or generation to viewers",async()=>{
  auth.canWrite=false;
  vi.mocked(apiRequest).mockResolvedValue({questions:[question],history:[]});
  open();
  expect(await screen.findByText("Confirm component")).toBeDisabled();
  expect(screen.queryByText("Save review")).toBeNull();
  expect(screen.queryByText("Generate reviewed plan")).toBeNull();
});
it("preserves a developer edit when a concurrent revision prevents saving",async()=>{
  vi.mocked(apiRequest).mockResolvedValueOnce({questions:[question],history:[]})
    .mockRejectedValueOnce(new Error("Review changed"));
  open();
  const field=await screen.findByLabelText("Review comments");
  fireEvent.change(field,{target:{value:"Check this"}});
  fireEvent.click(screen.getByText("Save review"));
  expect(await screen.findByRole("alert")).toHaveTextContent("Review changed");
  expect(field).toHaveValue("Check this");
});
