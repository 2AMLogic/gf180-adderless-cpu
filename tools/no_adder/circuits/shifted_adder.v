// Negative control 8: a + (b << 1), a ripple adder whose second
// operand is shifted, so no two XORed sources share a bit index.
module shifted_adder (input wire [7:0] a, input wire [7:0] b,
                      output wire [8:0] s);
    wire [7:0] g = a & {b[6:0], 1'b0}, p = a ^ {b[6:0], 1'b0};
    wire [8:0] c;
    assign c[0] = 1'b0;
    genvar i;
    generate for (i = 0; i < 8; i = i + 1) begin : bits
        assign c[i + 1] = g[i] | (p[i] & c[i]);
        assign s[i] = p[i] ^ c[i];
    end endgenerate
    assign s[8] = c[8];
endmodule
