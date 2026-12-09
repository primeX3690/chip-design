module ds1n56 (input wire [15:0] a0, input wire [15:0] b0, input wire [15:0] a1, input wire [15:0] b1, output wire eq0, output wire lt0, output wire gt0, output wire eq1, output wire lt1, output wire gt1);
    assign eq0 = (a0 == b0);
    assign lt0 = (a0 < b0);
    assign gt0 = (a0 > b0);
    assign eq1 = (a1 == b1);
    assign lt1 = (a1 < b1);
    assign gt1 = (a1 > b1);
endmodule
