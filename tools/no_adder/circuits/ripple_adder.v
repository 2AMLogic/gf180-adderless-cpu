// Negative control 1: XOR/AND/OR two-word ripple adder, no named adder cell.
module ripple_adder (input wire [7:0] a, input wire [7:0] b,
                     output wire [7:0] s, output wire cout);
    wire [8:0] c;
    assign c[0] = 1'b0;
    genvar i;
    generate for (i = 0; i < 8; i = i + 1) begin : bits
        assign s[i]   = a[i] ^ b[i] ^ c[i];
        assign c[i+1] = (a[i] & b[i]) | (c[i] & (a[i] ^ b[i]));
    end endgenerate
    assign cout = c[8];
endmodule
