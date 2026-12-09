module ds1n32 (input wire [15:0] a0, input wire [15:0] b0, output wire eq0, output wire lt0, output wire gt0);
    assign eq0 = (a0 == b0);
    assign lt0 = (a0 < b0);
    assign gt0 = (a0 > b0);
endmodule
