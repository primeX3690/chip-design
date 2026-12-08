module ds1n21 (input wire [7:0] x, output wire p, output wire a);
    assign p = ^x;
    assign a = &x;
endmodule
