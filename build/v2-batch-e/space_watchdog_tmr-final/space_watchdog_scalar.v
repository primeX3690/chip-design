module space_watchdog_scalar(input clk, rst, kick, enable, output expired,
    output [7:0] elapsed);
  reg [7:0] count;
  assign elapsed = count;
  assign expired = count >= 8'd64;
  always @(posedge clk) begin
    if (rst || kick) count <= 8'd0;
    else if (enable && !expired) count <= count + 8'd1;
  end
endmodule
